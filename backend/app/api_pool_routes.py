from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import Field
from sqlalchemy import select

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_lab_models import ApiPoolCategory, ApiPoolVariable, ApiWorkspaceVariables
from .api_lab_store import Variable, check_quota, commit_library, lock_workspace, owned_record, read_variables, save_variables
from .api_sandbox import SandboxError, sandbox_call
from .api_scope import (
    DEFAULT_CATEGORY, SCOPE_LABELS, CategoryName, PoolDefinitionInput, PoolVariableInput, ScopeInput, ScopeType,
    definition_for, random_value, scope_location,
)
from .api_workspace import StoredId, WorkspaceChange, WorkspaceRoute
from .api_workspace_schemas import JsonScalar, VariableName, is_secret_key
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests/pools', route_class=WorkspaceRoute, tags=['api-tests'])


class PoolCategoryInput(ScopeInput):
    name: CategoryName


class PoolPreview(PoolDefinitionInput):
    samples: int = Field(default=1, strict=True, ge=1, le=3)
    inputs: dict[VariableName, JsonScalar] = Field(default_factory=dict, max_length=24, repr=False)


def variable_view(row: ApiPoolVariable, owner_id: int) -> dict:
    value = None
    if not row.secret and row.source_type == 'fixed':
        value = definition_for(row).fixed_value(owner_id).value
    return {
        'id': row.id, 'name': row.name, 'scope_type': row.scope_type, 'scope_id': row.scope_id or None,
        'category': row.category, 'source_type': row.source_type, 'value': value,
        'rule': (row.rule_config or {}).get('rule'), 'script': (row.rule_config or {}).get('script', ''),
        'secret': row.secret, 'description': row.description,
    }


@router.get('')
def read_pool(
    db: Db, session: CurrentSession, scope_type: ScopeType = 'global',
    scope_id: Annotated[int | None, Query(ge=1, le=2**53 - 1)] = None, inherited: bool = True,
):
    if (scope_id is None) != (scope_type == 'global'):
        raise ApiError(422, 'API_TEST_POOL_SCOPE', '请选择有效的项目、模块或接口。')
    scope = ScopeInput(scope_type=scope_type, scope_id=scope_id)
    owner_id = session.user_id
    location = scope_location(db, owner_id, scope)
    keys = location.keys() if inherited else (scope.key,)
    by_scope = {key: [] for key in keys}
    for row in db.scalars(select(ApiPoolVariable).where(ApiPoolVariable.owner_id == owner_id).order_by(ApiPoolVariable.name)):
        key = (row.scope_type, row.scope_id)
        if key in by_scope:
            by_scope[key].append(variable_view(row, owner_id))
    if ('global', 0) in by_scope:
        legacy = db.get(ApiWorkspaceVariables, owner_id)
        existing = {item['name'] for item in by_scope[('global', 0)]}
        by_scope[('global', 0)] += [
            {'id': None, 'name': item.name, 'scope_type': 'global', 'scope_id': None, 'category': DEFAULT_CATEGORY,
             'source_type': 'fixed', 'value': None if item.secret else item.value, 'secret': item.secret,
             'description': '原工作区变量', 'rule': None, 'script': ''}
            for item in read_variables(legacy.variables if legacy else None, owner_id) if item.name not in existing
        ]
    categories = list(db.scalars(select(ApiPoolCategory.name).where(
        ApiPoolCategory.owner_id == owner_id,
        ApiPoolCategory.scope_type == scope.scope_type,
        ApiPoolCategory.scope_id == scope.key[1],
    ).order_by(ApiPoolCategory.name)))
    effective = {}
    for key in keys:
        for item in by_scope[key]:
            previous = effective.get(item['name'])
            effective[item['name']] = {
                **item, 'overrides': SCOPE_LABELS[previous['scope_type']] if previous is not None else None,
            }
    return {'categories': [DEFAULT_CATEGORY, *categories], 'items': by_scope[scope.key], 'effective': list(effective.values())}


@router.post('/categories', status_code=201, dependencies=[SAME_ORIGIN])
def create_category(details: PoolCategoryInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    scope_location(db, owner_id, details)
    if details.name == DEFAULT_CATEGORY:
        return {'name': DEFAULT_CATEGORY}
    check_quota(db, ApiPoolCategory, owner_id, 160)
    db.add(ApiPoolCategory(owner_id=owner_id, scope_type=details.scope_type, scope_id=details.key[1], name=details.name))
    commit_library(db)
    return {'name': details.name}


def save_definition(db: Db, owner_id: int, details: PoolVariableInput, row: ApiPoolVariable | None) -> dict:
    scope_location(db, owner_id, details)
    if details.category != DEFAULT_CATEGORY and db.scalar(select(ApiPoolCategory.id).where(
        ApiPoolCategory.owner_id == owner_id, ApiPoolCategory.scope_type == details.scope_type,
        ApiPoolCategory.scope_id == details.key[1], ApiPoolCategory.name == details.category,
    )) is None:
        raise ApiError(422, 'API_TEST_POOL_CATEGORY', '请先在当前作用域创建该分类。')
    if row is not None and (row.scope_type, row.scope_id) != details.key:
        raise ApiError(409, 'API_TEST_POOL_SCOPE_CHANGE', '请在目标作用域创建变量。')
    secret = details.secret or is_secret_key(details.name)
    stored = None
    if details.source_type == 'fixed':
        if 'value' not in details.model_fields_set and row is not None and row.source_type == 'fixed':
            old = definition_for(row).fixed_value(owner_id)
            value = old.value
            secret = secret or old.secret
        elif 'value' not in details.model_fields_set:
            raise ApiError(422, 'API_TEST_VARIABLE_VALUE_REQUIRED', '请输入固定变量值。')
        else:
            value = details.value
        stored = save_variables([Variable(name=details.name, value=value, secret=secret)], [], owner_id)
    elif details.script:
        try:
            sandbox_call('validate', script=details.script)
        except SandboxError as exc:
            raise ApiError(422, 'API_TEST_SANDBOX', str(exc)) from None
    if row is None:
        check_quota(db, ApiPoolVariable, owner_id, 400)
        row = ApiPoolVariable(owner_id=owner_id, scope_type=details.scope_type, scope_id=details.key[1])
        db.add(row)
    row.name, row.category, row.description = details.name, details.category, details.description
    row.source_type, row.secret, row.value = details.source_type, secret, stored
    row.rule_config = {'rule': details.rule.model_dump()} if details.rule else ({'script': details.script} if details.script else None)
    commit_library(db)
    return variable_view(row, owner_id)


@router.post('', status_code=201, dependencies=[SAME_ORIGIN])
def create_variable(details: PoolVariableInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return save_definition(db, owner_id, details, None)


@router.put('/{item_id}', dependencies=[SAME_ORIGIN])
def update_variable(item_id: StoredId, details: PoolVariableInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return save_definition(db, owner_id, details, owned_record(db, ApiPoolVariable, owner_id, item_id))


@router.delete('/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def delete_variable(item_id: StoredId, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_record(db, ApiPoolVariable, owner_id, item_id))
    db.commit()
    return Response(status_code=204)


@router.post('/preview', dependencies=[SAME_ORIGIN])
def preview_pool_variable(details: PoolPreview, _: WorkspaceChange):
    try:
        if details.rule is not None:
            samples = [random_value(details.rule) for _ in range(details.samples)]
        elif details.script:
            samples = [
                sandbox_call('script', script=details.script, values=details.inputs).get('result')
                for _ in range(details.samples)
            ]
        else:
            samples = [details.value]
    except SandboxError as exc:
        raise ApiError(422, 'API_TEST_SANDBOX', str(exc)) from None
    return {'samples': samples}
