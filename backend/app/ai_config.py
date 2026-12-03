from dataclasses import dataclass, field
from datetime import datetime, timezone
from json import loads
import os
from time import monotonic
from typing import Annotated, Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Path, Request, Response
import httpx
from pydantic import BaseModel, Field, SecretStr, StringConstraints, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .ai_model_config import AiModelConfig
from .api import ApiError, CurrentSession, Db, SAME_ORIGIN, require_csrf
from .db import utc_now
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX, COOKIE_NAME


Provider = Literal["openai", "deepseek"]
CheckStatus = Literal["available", "model_missing", "unauthorized", "rate_limited", "provider_error", "network_error"]
MODELS_URLS = {
    "openai": "https://api.openai.com/v1/models",
    "deepseek": "https://api.deepseek.com/models",
}
MAX_MODELS_BYTES = 512 * 1024
VERIFY_TIMEOUT = 6.0
CHECK_MESSAGES = {
    "available": "已连接提供商，当前模型可用。",
    "model_missing": "提供商已连通，但返回的列表中没有当前模型。请核对模型标识和权限。",
    "unauthorized": "提供商拒绝了密钥或模型列表权限。",
    "rate_limited": "提供商暂时限制了请求频率，请稍后再试。",
    "provider_error": "提供商暂时无法返回可验证的模型列表。",
    "network_error": "暂时无法连接提供商，请检查本机网络后重试。",
}

router = APIRouter(prefix=f"{API_PREFIX}/ai/model-configs", tags=["ai-model-configs"])
ConfigId = Annotated[int, Path(ge=1, le=2**63 - 1)]


class ModelConfigUpdate(InputSchema):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    model_id: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$",
    )]
    api_key: SecretStr | None = Field(default=None, repr=False)

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            key = value.get_secret_value().strip()
            if not 1 <= len(key) <= 512 or any(not 33 <= ord(char) <= 126 for char in key):
                raise ValueError("invalid API key format")
            return SecretStr(key)
        return value


class ModelConfigCreate(ModelConfigUpdate):
    provider: Provider
    api_key: SecretStr = Field(repr=False)


class ModelConfigView(BaseModel):
    id: int
    name: str
    provider: Provider
    model_id: str
    has_key: bool
    created_at: datetime
    updated_at: datetime
    last_checked_at: datetime | None
    last_check_status: CheckStatus | None

    @classmethod
    def from_row(cls, row: AiModelConfig) -> "ModelConfigView":
        return cls(
            id=row.id, name=row.name, provider=row.provider, model_id=row.model_id,
            has_key=bool(row.key_ciphertext), created_at=row.created_at.replace(tzinfo=timezone.utc),
            updated_at=row.updated_at.replace(tzinfo=timezone.utc),
            last_checked_at=row.last_checked_at.replace(tzinfo=timezone.utc) if row.last_checked_at else None,
            last_check_status=row.last_check_status,
        )


class ConnectionCheck(BaseModel):
    connected: bool
    model_available: bool
    status: CheckStatus
    message: str
    checked_at: datetime


@dataclass(frozen=True)
class ModelCredential:
    provider: str
    model_id: str
    api_key: str = field(repr=False)
    key_ciphertext: bytes = field(repr=False)


def credential_cipher() -> Fernet:
    return Fernet(os.environ.get("AI_CONFIG_ENCRYPTION_KEY", "").encode("ascii"))


def _box() -> Fernet:
    try:
        return credential_cipher()
    except (ValueError, UnicodeError):
        raise ApiError(503, "AI_KEY_STORE_UNAVAILABLE", "模型密钥存储暂不可用，请检查本机加密配置。") from None


def _credential_prefix(owner_id: int, provider: str) -> bytes:
    return f"{owner_id}:{provider}:".encode("ascii")


def _seal(owner_id: int, provider: str, key: SecretStr) -> bytes:
    return _box().encrypt(_credential_prefix(owner_id, provider) + key.get_secret_value().encode("ascii"))


def _owned_config(db: Db, owner_id: int, config_id: int, *, lock: bool = False) -> AiModelConfig:
    matching = select(AiModelConfig).where(AiModelConfig.id == config_id, AiModelConfig.owner_id == owner_id)
    row = db.scalar(matching.with_for_update() if lock else matching)
    if row is None:
        raise ApiError(404, "AI_MODEL_NOT_FOUND", "没有找到该模型配置。")
    return row


def _open_credential(row: AiModelConfig) -> ModelCredential:
    try:
        payload = _box().decrypt(row.key_ciphertext)
        prefix = _credential_prefix(row.owner_id, row.provider)
        if not payload.startswith(prefix) or len(payload) == len(prefix):
            raise InvalidToken
        return ModelCredential(row.provider, row.model_id, payload[len(prefix):].decode("ascii"), row.key_ciphertext)
    except (InvalidToken, UnicodeError):
        raise ApiError(503, "AI_KEY_UNREADABLE", "已保存的模型密钥无法解密，请重新填写密钥。") from None


def get_model_credential(db: Db, owner_id: int, config_id: int) -> ModelCredential:
    """Resolve a model credential server-side for its owning user only."""
    return _open_credential(_owned_config(db, owner_id, config_id))


def _commit_config(db: Db) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, "args", ())[:1] == (1062,):
            raise ApiError(409, "AI_MODEL_NAME_EXISTS", "已有同名模型配置。") from None
        raise


def _audit(db: Db, request: Request, owner_id: int, event: str) -> None:
    db.add(AuditLog(user_id=owner_id, event=event, request_id=request.state.request_id))


def _check_provider(credential: ModelCredential) -> CheckStatus:
    deadline = monotonic() + VERIFY_TIMEOUT
    headers = {"Authorization": f"Bearer {credential.api_key}", "Accept": "application/json", "Accept-Encoding": "identity"}
    try:
        with httpx.Client(timeout=httpx.Timeout(VERIFY_TIMEOUT, connect=3.0), trust_env=False, follow_redirects=False) as client:
            with client.stream("GET", MODELS_URLS[credential.provider], headers=headers) as response:
                if response.status_code in (401, 403):
                    return "unauthorized"
                if response.status_code == 429:
                    return "rate_limited"
                if response.status_code != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    return "provider_error"
                body = bytearray()
                for chunk in response.iter_raw():
                    if monotonic() >= deadline:
                        return "network_error"
                    if len(chunk) > MAX_MODELS_BYTES - len(body):
                        return "provider_error"
                    body.extend(chunk)
        payload = loads(body)
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list) or any(not isinstance(model, dict) or not isinstance(model.get("id"), str) for model in models):
            return "provider_error"
        return "available" if any(model["id"] == credential.model_id for model in models) else "model_missing"
    except httpx.HTTPError:
        return "network_error"
    except (ValueError, RecursionError):
        return "provider_error"


@router.get("")
def list_model_configs(session: CurrentSession, db: Db) -> list[ModelConfigView]:
    rows = db.scalars(select(AiModelConfig).where(AiModelConfig.owner_id == session.user_id).order_by(AiModelConfig.id.desc()))
    return [ModelConfigView.from_row(row) for row in rows]


@router.post("", status_code=201, dependencies=[SAME_ORIGIN])
def create_model_config(details: ModelConfigCreate, request: Request, session: CurrentSession, db: Db) -> ModelConfigView:
    require_csrf(request, request.cookies[COOKIE_NAME])
    row = AiModelConfig(
        owner_id=session.user_id, name=details.name, provider=details.provider, model_id=details.model_id,
        key_ciphertext=_seal(session.user_id, details.provider, details.api_key),
    )
    db.add(row)
    _audit(db, request, session.user_id, "ai_model_created")
    _commit_config(db)
    return ModelConfigView.from_row(row)


@router.patch("/{config_id}", dependencies=[SAME_ORIGIN])
def update_model_config(config_id: ConfigId, details: ModelConfigUpdate, request: Request, session: CurrentSession, db: Db) -> ModelConfigView:
    require_csrf(request, request.cookies[COOKIE_NAME])
    row = _owned_config(db, session.user_id, config_id, lock=True)
    if row.model_id != details.model_id or details.api_key is not None:
        row.last_checked_at = None
        row.last_check_status = None
    row.name = details.name
    row.model_id = details.model_id
    if details.api_key is not None:
        row.key_ciphertext = _seal(session.user_id, row.provider, details.api_key)
    _audit(db, request, session.user_id, "ai_model_updated")
    _commit_config(db)
    return ModelConfigView.from_row(row)


@router.delete("/{config_id}", status_code=204, dependencies=[SAME_ORIGIN])
def delete_model_config(config_id: ConfigId, request: Request, session: CurrentSession, db: Db) -> Response:
    require_csrf(request, request.cookies[COOKIE_NAME])
    db.delete(_owned_config(db, session.user_id, config_id, lock=True))
    _audit(db, request, session.user_id, "ai_model_deleted")
    db.commit()
    return Response(status_code=204)


@router.post("/{config_id}/verify", dependencies=[SAME_ORIGIN])
def verify_model_config(config_id: ConfigId, request: Request, session: CurrentSession, db: Db) -> ConnectionCheck:
    require_csrf(request, request.cookies[COOKIE_NAME])
    owner_id = session.user_id
    credential = get_model_credential(db, owner_id, config_id)
    db.rollback()

    status = _check_provider(credential)
    checked_at = utc_now()
    changed = db.execute(update(AiModelConfig).where(
        AiModelConfig.id == config_id, AiModelConfig.owner_id == owner_id,
        AiModelConfig.provider == credential.provider, AiModelConfig.model_id == credential.model_id,
        AiModelConfig.key_ciphertext == credential.key_ciphertext,
    ).values(last_checked_at=checked_at, last_check_status=status, updated_at=AiModelConfig.updated_at))
    if changed.rowcount != 1:
        db.rollback()
        raise ApiError(409, "AI_MODEL_CHANGED", "验证期间配置已变更，请重新验证。")
    _audit(db, request, owner_id, "ai_model_verified" if status == "available" else "ai_model_check_failed")
    db.commit()
    return ConnectionCheck(
        connected=status in ("available", "model_missing"), model_available=status == "available", status=status,
        message=CHECK_MESSAGES[status], checked_at=checked_at.replace(tzinfo=timezone.utc),
    )
