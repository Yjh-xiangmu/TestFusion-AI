from dataclasses import dataclass, field
from json import dumps, loads
import os
from typing import TypeVar

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .api import ApiError, Db
from .api_lab_models import ApiCollection, ApiEnvironment, ApiFolder, ApiWorkspaceVariables
from .api_targets import ExecutionTarget, TargetPolicyError, allowed_targets, resolve_local_send
from .api_workspace_schemas import DRAFT_TARGET, JsonScalar, VariableName, WorkspaceRequest, is_secret_key
from .config import get_settings
from .models import User
from .schemas import InputSchema


Row = TypeVar('Row')


class Variable(InputSchema):
    name: VariableName
    value: JsonScalar = Field(default=None, repr=False)
    secret: bool = False


@dataclass(frozen=True)
class ScopedValue:
    value: JsonScalar = field(repr=False)
    secret: bool = False
    source: str = '工作区'
    target_id: str | None = None


@dataclass(frozen=True)
class EnvironmentContext:
    target_id: str | None
    name: str | None
    variables: dict[str, ScopedValue]


def lock_workspace(db: Db, owner_id: int) -> None:
    db.rollback()
    if db.scalar(select(User.id).where(User.id == owner_id, User.status == 'active').with_for_update()) is None:
        raise ApiError(401, 'AUTH_REQUIRED', '请登录后继续。')


def owned_record(db: Db, model: type[Row], owner_id: int, row_id: int) -> Row:
    row = db.scalar(select(model).where(model.owner_id == owner_id, model.id == row_id))
    if row is None:
        raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '请求的工作区记录不存在。')
    return row


def check_quota(db: Db, model: type[Row], owner_id: int, limit: int) -> None:
    count = db.scalar(select(func.count()).select_from(model).where(model.owner_id == owner_id)) or 0
    if count >= limit:
        raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '已达到个人工作区的保存上限。')


def commit_library(db: Db) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, 'args', ())[:1] == (1062,):
            raise ApiError(409, 'API_LIBRARY_DUPLICATE', '同一范围内已存在该名称。') from None
        raise


def owned_folder(db: Db, owner_id: int, folder_id: int) -> ApiFolder:
    folder = db.scalar(select(ApiFolder).join(ApiCollection).where(
        ApiFolder.id == folder_id, ApiCollection.owner_id == owner_id,
    ))
    if folder is None:
        raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '目录不存在。')
    return folder


def allowed_workbench_targets(owner_id: int) -> dict[str, ExecutionTarget]:
    try:
        return allowed_targets(owner_id)
    except TargetPolicyError as exc:
        raise ApiError(503, 'API_TEST_TARGET_POLICY_INVALID', str(exc)) from None


def target_for_user(owner_id: int, target_id: str) -> ExecutionTarget:
    target = allowed_workbench_targets(owner_id).get(target_id)
    if target is None:
        raise ApiError(403, 'API_TEST_TARGET_UNAVAILABLE', '该测试目标未开放或当前账号未获授权。')
    return target


def target_for_request(
    targets: dict[str, ExecutionTarget], request: WorkspaceRequest, environment_target_id: str | None,
) -> ExecutionTarget:
    target = targets.get(environment_target_id or request.target_id)
    if target is not None:
        if request.origin is None or request.origin == target.origin:
            return target
        raise ApiError(422, 'API_TEST_ORIGIN_MISMATCH', '接口 URL 与当前执行目标地址不同，请切换目标或修改接口 URL。')
    if request.origin is not None and environment_target_id is None and request.target_id == DRAFT_TARGET:
        matches = [item for item in targets.values() if item.origin == request.origin]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ApiError(422, 'API_TEST_TARGET_AMBIGUOUS', '该 URL 对应多个授权目标，请选择一个用例默认目标。')
        if get_settings().api_test_local_send_enabled:
            try:
                return resolve_local_send(request.origin, 5.0)
            except TargetPolicyError as exc:
                raise ApiError(403, 'API_TEST_TARGET_UNAVAILABLE', str(exc)) from None
    raise ApiError(403, 'API_TEST_TARGET_UNAVAILABLE', '当前接口地址无可用的授权目标。')


def cipher() -> Fernet:
    try:
        return Fernet(os.getenv('AI_CONFIG_ENCRYPTION_KEY', '').encode('ascii'))
    except (ValueError, UnicodeError):
        raise ApiError(503, 'API_TEST_VARIABLE_KEY_REQUIRED', '工作区加密密钥不可用，请检查启动配置。') from None


def read_variables(secret_blob: bytes | None, owner_id: int) -> list[Variable]:
    if secret_blob is None:
        return []
    try:
        document = loads(cipher().decrypt(secret_blob))
        if not isinstance(document, dict) or document.get('owner') != owner_id:
            raise ValueError('variable owner mismatch')
        return TypeAdapter(list[Variable]).validate_python(document['variables'])
    except (InvalidToken, ValueError, KeyError, ValidationError):
        raise ApiError(503, 'API_TEST_VARIABLES_UNREADABLE', '已保存的变量无法解密，请核对环境的加密密钥。') from None


def save_variables(items: list[Variable], old: list[Variable], owner_id: int) -> bytes:
    old_values = {item.name: item for item in old}
    if len({item.name for item in items}) != len(items):
        raise ApiError(422, 'API_TEST_VARIABLE_DUPLICATE', '变量名不能重复。')
    records = []
    for item in items:
        previous = old_values.get(item.name)
        supplied = 'value' in item.model_fields_set
        if not supplied and previous is None:
            raise ApiError(422, 'API_TEST_VARIABLE_VALUE_REQUIRED', '新增变量时请填写变量值。')
        value = item.value if supplied else previous.value
        secret = item.secret or is_secret_key(item.name) or (not supplied and previous.secret)
        records.append({'name': item.name, 'value': value, 'secret': secret})
    encoded = dumps({'owner': owner_id, 'variables': records}, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(encoded) > 24 * 1024:
        raise ApiError(422, 'API_TEST_VARIABLES_TOO_LARGE', '变量总大小超过 24 KiB。')
    return cipher().encrypt(encoded)


def visible_variables(items: list[Variable]) -> list[dict]:
    return [{'name': item.name, 'secret': item.secret, 'configured': item.value is not None,
             'value': None if item.secret else item.value} for item in items]


def environment_context(db: Db, owner_id: int, environment_id: int | None) -> EnvironmentContext:
    shared = db.get(ApiWorkspaceVariables, owner_id)
    values = {item.name: ScopedValue(item.value, item.secret) for item in read_variables(shared.variables if shared else None, owner_id)}
    if environment_id is None:
        return EnvironmentContext(None, None, values)
    env = owned_record(db, ApiEnvironment, owner_id, environment_id)
    target_for_user(owner_id, env.target_id)
    values.update({item.name: ScopedValue(item.value, item.secret, '测试环境', env.target_id)
                   for item in read_variables(env.variables, owner_id)})
    return EnvironmentContext(env.target_id, env.name, values)


def with_public_overrides(base: dict[str, ScopedValue], overrides: dict[str, JsonScalar], source: str) -> dict[str, ScopedValue]:
    if any(name in base and base[name].secret for name in overrides):
        raise ApiError(422, 'API_TEST_SECRET_OVERRIDE', '临时变量和数据集不能覆盖已加密的敏感变量。')
    if not get_settings().api_test_local_send_enabled and any(is_secret_key(name) for name in overrides):
        raise ApiError(422, 'API_TEST_SECRET_OVERRIDE', '临时变量和数据集不能覆盖敏感变量。')
    return {**base, **{name: ScopedValue(value, secret=is_secret_key(name), source=source) for name, value in overrides.items()}}