import csv
from io import StringIO
from json import loads
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Request, Response
from pydantic import Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, select

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_lab_models import ApiCollection, ApiDataset, ApiEnvironment, ApiFolder, ApiPoolVariable, ApiWorkspaceVariables
from .api_lab_store import (
    Variable, allowed_workbench_targets, check_quota, commit_library, lock_workspace,
    owned_folder, owned_record, read_variables, save_variables, target_for_user, visible_variables,
)
from .api_targets import TargetId
from .api_scope import CategoryName, DEFAULT_CATEGORY, ScopeInput, scope_location
from .api_testing import reject_nonfinite
from .api_workspace import ImportRoute, WorkspaceChange, local_send_available
from .api_workspace_schemas import DatasetReadMode, JsonScalar, VariableName, WorkspaceId, WorkspaceName, is_secret_key
from .config import get_settings
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests', tags=['api-tests'], route_class=ImportRoute)
StoredId = Annotated[int, Path(ge=1, le=2**53 - 1)]


class NamedItem(InputSchema):
    name: WorkspaceName


class VariableList(InputSchema):
    variables: list[Variable] = Field(default_factory=list, max_length=40)


class EnvironmentInput(NamedItem, VariableList):
    target_id: TargetId


class FolderInput(NamedItem):
    collection_id: WorkspaceId


CsvDelimiter = Literal[',', ';', '\t', '|']


class DatasetInput(NamedItem, ScopeInput):
    rows: list[dict[VariableName, JsonScalar]] = Field(min_length=1, max_length=100)
    category: CategoryName = DEFAULT_CATEGORY
    delimiter: CsvDelimiter = ','
    has_header: bool = True
    read_mode: DatasetReadMode = 'sequential'

    @model_validator(mode='after')
    def reject_private_scope(self):
        if self.scope_type == 'api':
            raise ValueError('CSV datasets are global, project or module resources')
        return self

    @field_validator('rows')
    @classmethod
    def check_columns(cls, records):
        columns = list(records[0])
        if not columns or len(columns) > 24 or any(is_secret_key(name) for name in columns):
            raise ValueError('datasets require between 1 and 24 non-credential columns')
        if any(set(row) != set(columns) for row in records):
            raise ValueError('all dataset rows must provide the same columns')
        return [{name: row[name] for name in columns} for row in records]


class DatasetImport(InputSchema):
    format: Literal['csv', 'json']
    text: str = Field(min_length=1, max_length=256 * 1024, repr=False)
    delimiter: CsvDelimiter = ','
    has_header: bool = True


def variables_for(row: ApiEnvironment | ApiWorkspaceVariables | None, owner_id: int):
    return read_variables(row.variables if row else None, owner_id)


def environment_view(row: ApiEnvironment, owner_id: int, targets: dict) -> dict:
    return {'id': row.id, 'name': row.name, 'target_id': row.target_id, 'authorized': row.target_id in targets,
            'variables': visible_variables(variables_for(row, owner_id))}


def dataset_view(row: ApiDataset) -> dict:
    return {**dataset_summary(row), 'rows': row.rows}


def dataset_summary(row: ApiDataset) -> dict:
    return {'id': row.id, 'name': row.name, 'row_count': len(row.rows), 'columns': list(row.rows[0]) if row.rows else [],
            'scope_type': row.scope_type, 'scope_id': row.scope_id or None, 'category': row.category,
            'delimiter': row.delimiter, 'has_header': row.has_header, 'read_mode': row.read_mode}


@router.get('/library')
def get_library(db: Db, session: CurrentSession, request: Request):
    owner_id = session.user_id
    targets = allowed_workbench_targets(owner_id)
    collections = list(db.scalars(select(ApiCollection).where(ApiCollection.owner_id == owner_id).order_by(ApiCollection.name)))
    folders = db.scalars(select(ApiFolder).join(ApiCollection).where(ApiCollection.owner_id == owner_id).order_by(ApiFolder.name))
    scopes = db.scalars(select(ApiEnvironment).where(ApiEnvironment.owner_id == owner_id).order_by(ApiEnvironment.name))
    datasets = db.scalars(select(ApiDataset).where(ApiDataset.owner_id == owner_id).order_by(ApiDataset.name))
    variable_counts = {
        (kind, scope_id): count
        for kind, scope_id, count in db.execute(
            select(ApiPoolVariable.scope_type, ApiPoolVariable.scope_id, func.count()).where(
                ApiPoolVariable.owner_id == owner_id, ApiPoolVariable.scope_type.in_(['project', 'module']),
            ).group_by(ApiPoolVariable.scope_type, ApiPoolVariable.scope_id)
        )
    }
    return {
        'local_send_enabled': local_send_available(request),
        'public_read_enabled': get_settings().api_test_public_read_enabled,
        'targets': [{'id': target.id, 'name': target.name, 'origin': target.origin,
                     'routes': [route.model_dump() for route in target.grants]} for target in targets.values()],
        'collections': [{'id': row.id, 'name': row.name, 'variable_count': variable_counts.get(('project', row.id), 0)}
                        for row in collections],
        'folders': [{'id': row.id, 'name': row.name, 'collection_id': row.collection_id,
                     'variable_count': variable_counts.get(('module', row.id), 0)} for row in folders],
        'environments': [environment_view(row, owner_id, targets) for row in scopes],
        'datasets': [dataset_summary(row) for row in datasets],
        'variables': visible_variables(variables_for(db.get(ApiWorkspaceVariables, owner_id), owner_id)),
    }


@router.post('/collections', status_code=201, dependencies=[SAME_ORIGIN])
def create_collection(details: NamedItem, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiCollection, owner_id, 30)
    row = ApiCollection(owner_id=owner_id, name=details.name)
    db.add(row)
    commit_library(db)
    return {'id': row.id, 'name': row.name}


@router.put('/collections/{item_id}', dependencies=[SAME_ORIGIN])
def rename_collection(item_id: StoredId, details: NamedItem, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiCollection, owner_id, item_id)
    row.name = details.name
    commit_library(db)
    return {'id': row.id, 'name': row.name}


@router.delete('/collections/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def delete_collection(item_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_record(db, ApiCollection, owner_id, item_id))
    db.commit()
    return Response(status_code=204)


@router.post('/folders', status_code=201, dependencies=[SAME_ORIGIN])
def create_folder(details: FolderInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    owned_record(db, ApiCollection, owner_id, details.collection_id)
    existing = list(db.scalars(select(ApiFolder.id).where(ApiFolder.collection_id == details.collection_id).limit(30)))
    if len(existing) >= 30:
        raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '该项目的模块数量已达上限。')
    row = ApiFolder(collection_id=details.collection_id, name=details.name)
    db.add(row)
    commit_library(db)
    return {'id': row.id, 'name': row.name, 'collection_id': row.collection_id}


@router.put('/folders/{item_id}', dependencies=[SAME_ORIGIN])
def rename_folder(item_id: StoredId, details: NamedItem, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_folder(db, owner_id, item_id)
    row.name = details.name
    commit_library(db)
    return {'id': row.id, 'name': row.name, 'collection_id': row.collection_id}


@router.delete('/folders/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def remove_folder(item_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_folder(db, owner_id, item_id))
    db.commit()
    return Response(status_code=204)


@router.put('/variables', dependencies=[SAME_ORIGIN])
def update_variables(details: VariableList, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = db.get(ApiWorkspaceVariables, owner_id)
    stored = save_variables(details.variables, variables_for(row, owner_id), owner_id)
    if row is None:
        db.add(ApiWorkspaceVariables(owner_id=owner_id, variables=stored))
    else:
        row.variables = stored
    db.commit()
    return {'variables': visible_variables(read_variables(stored, owner_id))}


@router.post('/environments', status_code=201, dependencies=[SAME_ORIGIN])
def create_environment(details: EnvironmentInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    target = target_for_user(owner_id, details.target_id)
    lock_workspace(db, owner_id)
    check_quota(db, ApiEnvironment, owner_id, 20)
    row = ApiEnvironment(owner_id=owner_id, name=details.name, target_id=target.id,
                         variables=save_variables(details.variables, [], owner_id))
    db.add(row)
    commit_library(db)
    return environment_view(row, owner_id, {target.id: target})


@router.put('/environments/{item_id}', dependencies=[SAME_ORIGIN])
def update_environment(item_id: StoredId, details: EnvironmentInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    target = target_for_user(owner_id, details.target_id)
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiEnvironment, owner_id, item_id)
    if row.target_id != target.id:
        raise ApiError(409, 'API_TEST_ENV_TARGET_FIXED', '请为不同目标创建一个新环境。')
    row.variables = save_variables(details.variables, variables_for(row, owner_id), owner_id)
    row.name = details.name
    commit_library(db)
    return environment_view(row, owner_id, {target.id: target})


@router.delete('/environments/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def remove_environment(item_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_record(db, ApiEnvironment, owner_id, item_id))
    db.commit()
    return Response(status_code=204)


@router.post('/datasets/parse', dependencies=[SAME_ORIGIN])
def parse_dataset(details: DatasetImport, _: WorkspaceChange):
    try:
        content = details.text.lstrip('\ufeff')
        if len(content.encode('utf-8')) > 256 * 1024:
            raise ValueError
        if details.format == 'json':
            rows = loads(content, parse_constant=reject_nonfinite)
        else:
            reader = csv.reader(StringIO(content, newline=''), delimiter=details.delimiter, strict=True)
            first = next(reader, [])
            columns = [value.strip() for value in first] if details.has_header else [
                f'column_{index}' for index in range(1, len(first) + 1)
            ]
            if not columns or len(columns) != len(set(columns)):
                raise ValueError
            rows = [] if details.has_header else [dict(zip(columns, first))]
            for row in reader:
                if not row:
                    continue
                if len(rows) >= 100 or len(row) != len(columns):
                    raise ValueError
                rows.append(dict(zip(columns, row)))
        parsed = DatasetInput(name='导入预览', rows=rows)
    except (ValueError, csv.Error, ValidationError, RecursionError):
        raise ApiError(422, 'API_TEST_DATASET_INVALID', '数据集需包含 1–100 行、相同的 1–24 个字段，字段名需可作变量且不含凭证。') from None
    return {'rows': parsed.rows}


@router.post('/datasets', status_code=201, dependencies=[SAME_ORIGIN])
def create_dataset(details: DatasetInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiDataset, owner_id, 30)
    scope_location(db, owner_id, details)
    row = ApiDataset(
        owner_id=owner_id, name=details.name, rows=details.rows, scope_type=details.scope_type, scope_id=details.key[1],
        category=details.category, delimiter=details.delimiter, has_header=details.has_header, read_mode=details.read_mode,
    )
    db.add(row)
    commit_library(db)
    return dataset_view(row)


@router.get('/datasets/{item_id}')
def get_dataset(item_id: StoredId, db: Db, session: CurrentSession):
    return dataset_view(owned_record(db, ApiDataset, session.user_id, item_id))


@router.put('/datasets/{item_id}', dependencies=[SAME_ORIGIN])
def update_dataset(item_id: StoredId, details: DatasetInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiDataset, owner_id, item_id)
    row.name, row.rows = details.name, details.rows
    if {'scope_type', 'scope_id'} & details.model_fields_set:
        scope_location(db, owner_id, details)
        row.scope_type, row.scope_id = details.key
    for field in ('category', 'delimiter', 'has_header', 'read_mode'):
        if field in details.model_fields_set:
            setattr(row, field, getattr(details, field))
    commit_library(db)
    return dataset_view(row)


@router.delete('/datasets/{item_id}', status_code=204, dependencies=[SAME_ORIGIN])
def remove_dataset(item_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    db.delete(owned_record(db, ApiDataset, owner_id, item_id))
    db.commit()
    return Response(status_code=204)
