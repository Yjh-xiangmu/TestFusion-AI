from datetime import timezone
from json import dumps, loads
import logging

from cryptography.fernet import InvalidToken
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from .ai_config import credential_cipher
from .api import ApiError, Db
from .api_lab_models import ApiProjectDatabase, ApiProjectDatabaseRun


SQL_HISTORY_LIMIT = 20
logger = logging.getLogger("testfusion.project_database")


def _snapshot_prefix(db_id: int) -> bytes:
    return f"project-sql-history:{db_id}:".encode()


def save_sql_history(db: Db, owner: int, project: int, db_id: int, snapshot: dict) -> int | None:
    try:
        encrypted = credential_cipher().encrypt(
            _snapshot_prefix(db_id) + dumps(snapshot, ensure_ascii=False, allow_nan=False).encode(),
        )
        connection_id = db.scalar(select(ApiProjectDatabase.id).where(
            ApiProjectDatabase.id == db_id, ApiProjectDatabase.owner_id == owner,
            ApiProjectDatabase.collection_id == project,
        ).with_for_update())
        if connection_id is None:
            db.rollback()
            return None
        row = ApiProjectDatabaseRun(
            database_id=db_id, status=snapshot["status"], mode=snapshot["mode"], result_count=len(snapshot["results"]),
            duration_ms=snapshot["duration_ms"], encrypted_snapshot=encrypted,
        )
        db.add(row)
        db.flush()
        old_ids = list(db.scalars(select(ApiProjectDatabaseRun.id).where(
            ApiProjectDatabaseRun.database_id == db_id,
        ).order_by(ApiProjectDatabaseRun.id.desc()).offset(SQL_HISTORY_LIMIT)))
        if old_ids:
            db.execute(delete(ApiProjectDatabaseRun).where(ApiProjectDatabaseRun.id.in_(old_ids)))
        db.commit()
        return row.id
    except (SQLAlchemyError, ValueError, UnicodeError) as error:
        db.rollback()
        logger.warning("SQL history write failed type=%s", type(error).__name__)
        return None


def sql_history(db: Db, db_id: int) -> list[dict]:
    rows = db.execute(select(
        ApiProjectDatabaseRun.id, ApiProjectDatabaseRun.status, ApiProjectDatabaseRun.mode,
        ApiProjectDatabaseRun.result_count, ApiProjectDatabaseRun.duration_ms, ApiProjectDatabaseRun.created_at,
    ).where(ApiProjectDatabaseRun.database_id == db_id)
        .order_by(ApiProjectDatabaseRun.id.desc()).limit(SQL_HISTORY_LIMIT))
    return [{
        "id": row.id, "status": row.status, "mode": row.mode, "result_count": row.result_count,
        "duration_ms": row.duration_ms, "created_at": row.created_at.replace(tzinfo=timezone.utc),
    } for row in rows]


def read_sql_history(db: Db, db_id: int, run_id: int) -> dict:
    row = db.scalar(select(ApiProjectDatabaseRun).where(
        ApiProjectDatabaseRun.id == run_id, ApiProjectDatabaseRun.database_id == db_id,
    ))
    if row is None:
        raise ApiError(404, "PROJECT_SQL_RUN_NOT_FOUND", "当前连接中找不到这次执行记录。")
    try:
        encrypted = credential_cipher().decrypt(row.encrypted_snapshot)
        marker = _snapshot_prefix(db_id)
        if not encrypted.startswith(marker):
            raise InvalidToken
        data = loads(encrypted[len(marker):])
    except (InvalidToken, ValueError, UnicodeError):
        raise ApiError(503, "PROJECT_SQL_HISTORY_UNREADABLE", "该次 SQL 执行快照暂不可读。") from None
    return {**data, "history_id": row.id, "created_at": row.created_at.replace(tzinfo=timezone.utc)}
