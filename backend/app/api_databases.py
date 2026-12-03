from datetime import datetime, timezone
from typing import Annotated, Literal

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Path, Request, Response
from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator
from sqlalchemy import select

from .ai_config import credential_cipher
from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_database_execution import (
    MAX_SQL_CHARS, ProjectDatabaseCredentials, ProjectDatabaseTarget, execute_project_sql,
    inspect_project_tables, normalize_host, test_project_connection, validate_target,
)
from .api_lab_models import ApiCollection, ApiProjectDatabase
from .api_lab_store import commit_library, lock_workspace, owned_record
from .api_workspace import WorkspaceChange
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f"{API_PREFIX}/api-tests/projects/{{collection_id}}/databases", tags=["api-project-databases"])
StoredId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Host = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
ConnectionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
Port = Annotated[int, Field(strict=True, ge=1, le=65535)]


class ConnectionPassword(InputSchema):
    password: SecretStr | None = Field(default=None, max_length=512, repr=False)

    @field_validator("password")
    @classmethod
    def password_format(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and "\x00" in value.get_secret_value():
            raise ValueError("密码不能包含空字符。")
        return value

    def supplied_password(self) -> str | None:
        value = self.password.get_secret_value() if self.password else ""
        return value or None


class ConnectionInput(ConnectionPassword):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    db_type: Literal["mysql"] = "mysql"
    host: Host
    port: Port = 3306
    database_name: ConnectionText
    username: ConnectionText
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""


class ConnectionTestInput(ConnectionPassword):
    db_id: Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)] | None = None
    host: Host | None = None
    port: Port | None = None
    database_name: ConnectionText | None = None
    username: ConnectionText | None = None


class ConnectionView(BaseModel):
    id: int
    collection_id: int
    name: str
    db_type: str
    host: str
    port: int
    database_name: str
    username: str
    has_password: bool
    description: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: ApiProjectDatabase) -> "ConnectionView":
        return cls(
            id=row.id, collection_id=row.collection_id, name=row.name, db_type=row.db_type, host=row.host,
            port=row.port, database_name=row.database_name, username=row.username,
            has_password=bool(row.encrypted_password), description=row.description,
            created_at=row.created_at.replace(tzinfo=timezone.utc), updated_at=row.updated_at.replace(tzinfo=timezone.utc),
        )


class QueryInput(InputSchema):
    sql: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_SQL_CHARS)] = Field(repr=False)
    read_only: bool = Field(default=True, strict=True)


def _owned_database(db: Db, owner_id: int, collection_id: int, db_id: int) -> ApiProjectDatabase:
    owned_record(db, ApiCollection, owner_id, collection_id)
    row = owned_record(db, ApiProjectDatabase, owner_id, db_id)
    if row.collection_id != collection_id:
        raise ApiError(404, "API_TEST_WORKSPACE_NOT_FOUND", "请求的工作区记录不存在。")
    return row


def _password_prefix(owner_id: int, collection_id: int) -> bytes:
    return f"api-project-db:{owner_id}:{collection_id}:".encode("ascii")


def _encrypt_password(password: str, owner_id: int, collection_id: int) -> str:
    try:
        return credential_cipher().encrypt(_password_prefix(owner_id, collection_id) + password.encode()).decode("ascii")
    except (ValueError, UnicodeError):
        raise ApiError(503, "PROJECT_DB_KEY_REQUIRED", "数据库密码加密不可用，请检查平台启动配置。") from None


def _decrypt_password(row: ApiProjectDatabase) -> str:
    try:
        payload = credential_cipher().decrypt(row.encrypted_password.encode("ascii"))
        prefix = _password_prefix(row.owner_id, row.collection_id)
        if not payload.startswith(prefix) or len(payload) == len(prefix):
            raise InvalidToken
        return payload[len(prefix):].decode()
    except (InvalidToken, ValueError, UnicodeError):
        raise ApiError(503, "PROJECT_DB_PASSWORD_UNREADABLE", "已保存的数据库密码无法解密，请编辑并重新填写密码。") from None


def _target(host: str, port: int, database_name: str | None) -> ProjectDatabaseTarget:
    try:
        if database_name is not None and "\x00" in database_name:
            raise ValueError("库名不能包含空字符。")
        return ProjectDatabaseTarget(normalize_host(host), port, database_name)
    except ValueError as exc:
        raise ApiError(422, "PROJECT_DB_TARGET_INVALID", str(exc)) from None


def load_project_database(db: Db, owner_id: int, collection_id: int, db_id: int) -> ProjectDatabaseCredentials:
    """Load an owned connection for the console or a later database assertion."""
    row = _owned_database(db, owner_id, collection_id, db_id)
    return ProjectDatabaseCredentials(
        _target(row.host, row.port, row.database_name), row.username, _decrypt_password(row),
    )


def _audit(db: Db, request: Request, owner_id: int, event: str) -> None:
    db.add(AuditLog(user_id=owner_id, event=event, request_id=request.state.request_id))


@router.get("")
def list_databases(collection_id: StoredId, db: Db, session: CurrentSession) -> list[ConnectionView]:
    owner_id = session.user_id
    owned_record(db, ApiCollection, owner_id, collection_id)
    rows = db.scalars(select(ApiProjectDatabase).where(
        ApiProjectDatabase.owner_id == owner_id, ApiProjectDatabase.collection_id == collection_id,
    ).order_by(ApiProjectDatabase.name, ApiProjectDatabase.id))
    return [ConnectionView.from_row(row) for row in rows]


@router.post("", status_code=201, dependencies=[SAME_ORIGIN])
def create_database(collection_id: StoredId, details: ConnectionInput, db: Db, session: WorkspaceChange, request: Request) -> ConnectionView:
    owner_id = session.user_id
    owned_record(db, ApiCollection, owner_id, collection_id)
    db.rollback()
    target = _target(details.host, details.port, details.database_name)
    validate_target(target)
    password = details.supplied_password()
    if password is None:
        raise ApiError(422, "PROJECT_DB_PASSWORD_REQUIRED", "请填写数据库密码。")
    encrypted = _encrypt_password(password, owner_id, collection_id)
    lock_workspace(db, owner_id)
    owned_record(db, ApiCollection, owner_id, collection_id)
    row = ApiProjectDatabase(
        owner_id=owner_id, collection_id=collection_id, host=target.host, encrypted_password=encrypted,
        **details.model_dump(exclude={"host", "password"}),
    )
    db.add(row)
    _audit(db, request, owner_id, "api_project_db_created")
    commit_library(db)
    return ConnectionView.from_row(row)


@router.put("/{db_id}", dependencies=[SAME_ORIGIN])
def update_database(collection_id: StoredId, db_id: StoredId, details: ConnectionInput, db: Db, session: WorkspaceChange, request: Request) -> ConnectionView:
    owner_id = session.user_id
    _owned_database(db, owner_id, collection_id, db_id)
    db.rollback()
    target = _target(details.host, details.port, details.database_name)
    validate_target(target)
    lock_workspace(db, owner_id)
    row = _owned_database(db, owner_id, collection_id, db_id)
    row.host = target.host
    for key, value in details.model_dump(exclude={"host", "password"}).items():
        setattr(row, key, value)
    password = details.supplied_password()
    if password is not None:
        row.encrypted_password = _encrypt_password(password, owner_id, collection_id)
    _audit(db, request, owner_id, "api_project_db_updated")
    commit_library(db)
    return ConnectionView.from_row(row)


@router.delete("/{db_id}", status_code=204, dependencies=[SAME_ORIGIN])
def delete_database(collection_id: StoredId, db_id: StoredId, db: Db, session: WorkspaceChange, request: Request) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(_owned_database(db, owner_id, collection_id, db_id))
    _audit(db, request, owner_id, "api_project_db_deleted")
    commit_library(db)
    return Response(status_code=204)


@router.post("/test", dependencies=[SAME_ORIGIN])
def test_database(collection_id: StoredId, details: ConnectionTestInput, db: Db, session: WorkspaceChange, request: Request) -> dict:
    owner_id = session.user_id
    owned_record(db, ApiCollection, owner_id, collection_id)
    row = _owned_database(db, owner_id, collection_id, details.db_id) if details.db_id is not None else None
    host = details.host or (row.host if row else None)
    port = details.port or (row.port if row else 3306)
    database_name = details.database_name or (row.database_name if row else None)
    username = details.username or (row.username if row else None)
    password = details.supplied_password()
    if password is None and row is not None:
        password = _decrypt_password(row)
    if not host or not username or password is None:
        raise ApiError(422, "PROJECT_DB_CONNECTION_INCOMPLETE", "请填写主机、用户名和密码。")
    credentials = ProjectDatabaseCredentials(_target(host, port, database_name), username, password)
    _audit(db, request, owner_id, "api_project_db_test")
    db.commit()
    return {"connected": True, "version": test_project_connection(credentials)}


@router.get("/{db_id}/tables")
def database_tables(collection_id: StoredId, db_id: StoredId, db: Db, session: CurrentSession) -> list[dict]:
    credentials = load_project_database(db, session.user_id, collection_id, db_id)
    db.rollback()
    return inspect_project_tables(credentials)


@router.post("/{db_id}/query", dependencies=[SAME_ORIGIN])
def query_database(collection_id: StoredId, db_id: StoredId, details: QueryInput, db: Db, session: WorkspaceChange, request: Request) -> dict:
    owner_id = session.user_id
    credentials = load_project_database(db, owner_id, collection_id, db_id)
    _audit(db, request, owner_id, "api_project_db_query")
    db.commit()
    return execute_project_sql(credentials, details.sql, read_only=details.read_only)
