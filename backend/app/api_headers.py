from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field, StringConstraints, field_validator, model_validator
from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN, require_csrf
from .api_lab_store import check_quota, commit_library, lock_workspace, owned_record
from .api_scope import SCOPE_LABELS, ScopeInput, ScopeKey, ScopeType, WorkbenchLocation, scope_location
from .api_testing import DemoRunRoute
from .api_workspace_schemas import HeaderName, RequestHeader, allowed_header
from .db import Base, utc_now
from .models import UserSession
from .security import API_PREFIX, COOKIE_NAME


HeaderStoredId = Annotated[int, Path(ge=1, le=2**53 - 1)]
HeaderValue = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2048, pattern=r'^[!-~](?:[ -~]*[!-~])?$'),
]


class HeaderRoute(DemoRunRoute):
    max_request_bytes = 128 * 1024


def require_header_change(request: Request, session: CurrentSession) -> UserSession:
    require_csrf(request, request.cookies[COOKIE_NAME])
    return session


HeaderChange = Annotated[UserSession, Depends(require_header_change)]
router = APIRouter(prefix=f'{API_PREFIX}/api-tests/pools/headers', route_class=HeaderRoute, tags=['api-tests'])


class ApiPoolHeader(Base):
    __tablename__ = 'api_pool_headers'
    __table_args__ = (
        UniqueConstraint('owner_id', 'scope_type', 'scope_id', 'name_lower', name='uq_api_pool_header_scope_name'),
        Index('ix_api_pool_headers_owner_scope', 'owner_id', 'scope_type', 'scope_id'),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    scope_type: Mapped[str] = mapped_column(String(12))
    scope_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(64))
    name_lower: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(String(2048))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default='1')
    description: Mapped[str] = mapped_column(String(200), default='', server_default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class PoolHeaderInput(ScopeInput):
    name: HeaderName
    value: HeaderValue = Field(repr=False)
    enabled: bool = Field(default=True, strict=True)
    description: str = Field(default='', max_length=200)

    @field_validator('name')
    @classmethod
    def check_header_name(cls, value: str) -> str:
        if not allowed_header(value):
            raise ValueError('不允许配置系统保留请求头')
        return value

    @model_validator(mode='after')
    def reject_api_scope(self):
        if self.scope_type == 'api':
            raise ValueError('公共请求头仅支持全局、项目或模块层级')
        return self


@dataclass(frozen=True)
class PoolHeaderDefinition:
    id: int
    scope_type: str
    scope_id: int | None
    name: str
    name_lower: str
    value: str
    enabled: bool
    description: str


def header_definition(row: ApiPoolHeader) -> PoolHeaderDefinition:
    return PoolHeaderDefinition(
        id=row.id,
        scope_type=row.scope_type,
        scope_id=row.scope_id or None,
        name=row.name,
        name_lower=row.name_lower,
        value=row.value,
        enabled=row.enabled,
        description=row.description,
    )


def header_view(row: ApiPoolHeader) -> dict:
    return {
        'id': row.id,
        'scope_type': row.scope_type,
        'scope_id': row.scope_id or None,
        'name': row.name,
        'value': row.value,
        'enabled': row.enabled,
        'description': row.description,
    }


def header_snapshot(
    db: Db, owner_id: int, locations: list[WorkbenchLocation],
) -> dict[ScopeKey, list[PoolHeaderDefinition]]:
    keys = {key for location in locations for key in location.keys() if key[0] != 'api'}
    definitions: dict[ScopeKey, list[PoolHeaderDefinition]] = {}
    if not keys:
        return definitions
    rows = db.scalars(
        select(ApiPoolHeader).where(
            ApiPoolHeader.owner_id == owner_id,
            ApiPoolHeader.enabled.is_(True),
        ).order_by(ApiPoolHeader.id)
    )
    for row in rows:
        key = (row.scope_type, row.scope_id)
        if key in keys:
            definitions.setdefault(key, []).append(header_definition(row))
    return definitions


def resolved_headers_for(
    snapshot: dict[ScopeKey, list[PoolHeaderDefinition]], location: WorkbenchLocation,
) -> list[PoolHeaderDefinition]:
    merged: dict[str, PoolHeaderDefinition] = {}
    for key in location.keys():
        if key[0] == 'api':
            continue
        for item in snapshot.get(key, ()):
            merged[item.name_lower] = item
    return list(merged.values())


def active_inherited_headers(
    snapshot: dict[ScopeKey, list[PoolHeaderDefinition]],
    location: WorkbenchLocation,
    disabled_headers: list[str],
    own_headers: list[RequestHeader],
) -> list[PoolHeaderDefinition]:
    disabled = {item.lower() for item in disabled_headers}
    overridden = {item.name.lower() for item in own_headers if item.enabled}
    return [
        item for item in resolved_headers_for(snapshot, location)
        if item.name_lower not in disabled and item.name_lower not in overridden
    ]


@router.get('')
def read_header_pool(
    db: Db, session: CurrentSession, scope_type: ScopeType = 'global',
    scope_id: Annotated[int | None, Query(ge=1, le=2**53 - 1)] = None, inherited: bool = True,
):
    if (scope_id is None) != (scope_type == 'global'):
        raise ApiError(422, 'API_TEST_POOL_SCOPE', '请选择有效的项目、模块或接口。')
    scope = ScopeInput(scope_type=scope_type, scope_id=scope_id)
    owner_id = session.user_id
    location = scope_location(db, owner_id, scope)
    keys = tuple(key for key in (location.keys() if inherited else (scope.key,)) if key[0] != 'api')
    by_scope: dict[ScopeKey, list[dict]] = {key: [] for key in keys}
    for row in db.scalars(
        select(ApiPoolHeader).where(ApiPoolHeader.owner_id == owner_id).order_by(ApiPoolHeader.name_lower, ApiPoolHeader.id)
    ):
        key = (row.scope_type, row.scope_id)
        if key in by_scope:
            by_scope[key].append(header_view(row))

    effective: dict[str, dict] = {}
    for key in keys:
        for item in by_scope[key]:
            if not item['enabled']:
                continue
            lower = item['name'].lower()
            previous = effective.get(lower)
            effective[lower] = {
                **item,
                'overrides': SCOPE_LABELS[previous['scope_type']] if previous is not None else None,
            }
    return {
        'items': by_scope.get(scope.key, []),
        'effective': list(effective.values()),
    }


def save_header(db: Db, owner_id: int, details: PoolHeaderInput, row: ApiPoolHeader | None) -> dict:
    scope_location(db, owner_id, details)
    if row is not None and (row.scope_type, row.scope_id) != details.key:
        raise ApiError(409, 'API_TEST_POOL_SCOPE_CHANGE', '请在目标作用域创建公共请求头。')
    if row is None:
        check_quota(db, ApiPoolHeader, owner_id, 200)
        row = ApiPoolHeader(owner_id=owner_id, scope_type=details.scope_type, scope_id=details.key[1])
        db.add(row)
    row.name = details.name
    row.name_lower = details.name.lower()
    row.value = details.value
    row.enabled = details.enabled
    row.description = details.description.strip()
    commit_library(db)
    return header_view(row)


@router.post('', status_code=201, dependencies=[SAME_ORIGIN])
def create_header(details: PoolHeaderInput, db: Db, session: HeaderChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return save_header(db, owner_id, details, None)


@router.put('/{item_id}', dependencies=[SAME_ORIGIN])
def update_header(item_id: HeaderStoredId, details: PoolHeaderInput, db: Db, session: HeaderChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return save_header(db, owner_id, details, owned_record(db, ApiPoolHeader, owner_id, item_id))


@router.delete('/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def delete_header(item_id: HeaderStoredId, db: Db, session: HeaderChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_record(db, ApiPoolHeader, owner_id, item_id))
    db.commit()
    return Response(status_code=204)