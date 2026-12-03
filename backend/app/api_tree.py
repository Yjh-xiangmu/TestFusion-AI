from copy import deepcopy
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import func, select

from .api import ApiError, Db, SAME_ORIGIN
from .api_lab_models import ApiDataset, ApiPoolVariable
from .api_lab_store import check_quota, lock_workspace, owned_record
from .api_scope import WorkbenchLocation, dataset_accessible, owned_location, pool_layers, pool_snapshot
from .api_workspace import (
    MAX_CASES, MAX_SCENARIOS, WorkspaceChange, WorkspaceRoute, case_record, scenario_record,
)
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceScenario
from .api_workspace_schemas import ScenarioStep, VARIABLE, WorkspaceId
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests/tree', route_class=WorkspaceRoute, tags=['api-tests'])
NodeKind = Literal['case', 'flow']
TreeNode = ApiWorkspaceCase | ApiWorkspaceScenario


class TreeLocation(InputSchema):
    project_id: WorkspaceId | None = None
    module_id: WorkspaceId | None = None
    flow_id: WorkspaceId | None = None


class TreeAnchor(InputSchema):
    kind: NodeKind
    id: WorkspaceId
    side: Literal['before', 'after']
    step_index: int | None = Field(default=None, strict=True, ge=0, lt=30)


class TreeAction(InputSchema):
    kind: NodeKind
    id: WorkspaceId
    destination: TreeLocation
    source_flow_id: WorkspaceId | None = None
    source_step_index: int | None = Field(default=None, strict=True, ge=0, lt=30)
    anchor: TreeAnchor | None = None
    confirm_missing: bool = False


class FlowImport(InputSchema):
    flow_id: WorkspaceId
    case_ids: list[WorkspaceId] = Field(min_length=1, max_length=30)
    confirm_missing: bool = False


def destination_for(db: Db, owner: int, details: TreeAction) -> tuple[WorkbenchLocation, ApiWorkspaceScenario | None]:
    target = details.destination
    if target.flow_id is not None:
        if details.kind == 'flow':
            raise ApiError(422, 'API_TEST_TREE_FLOW_NESTING', '业务流程只能放到模块下。')
        flow = owned_record(db, ApiWorkspaceScenario, owner, target.flow_id)
        if (target.project_id is not None and target.project_id != flow.collection_id
                or target.module_id is not None and target.module_id != flow.folder_id):
            raise ApiError(422, 'API_TEST_FLOW_LOCATION', '目标流程与项目或模块不匹配。')
        return WorkbenchLocation(flow.collection_id, flow.folder_id), flow
    location = owned_location(db, owner, target.project_id, target.module_id)
    if details.kind == 'flow' and location.module_id is None:
        raise ApiError(422, 'API_TEST_TREE_MODULE_REQUIRED', '请为业务流程选择一个目标模块。')
    return location, None


def case_location(row: ApiWorkspaceCase) -> WorkbenchLocation:
    return WorkbenchLocation(row.collection_id, row.folder_id, row.id)


def references(value):
    if isinstance(value, str):
        yield from VARIABLE.findall(value)
    elif isinstance(value, dict):
        for part in value.values():
            yield from references(part)
    elif isinstance(value, list):
        for part in value:
            yield from references(part)


def scope_warnings(
    db: Db, owner: int, cases: list[ApiWorkspaceCase], location: WorkbenchLocation,
    flow: ApiWorkspaceScenario | None = None,
) -> tuple[list[str], bool]:
    old_locations = [case_location(case) for case in cases]
    snapshot = pool_snapshot(db, owner, [location, *old_locations])
    missing = set()
    for case, old in zip(cases, old_locations):
        before = pool_layers(snapshot, old).keys()
        after = pool_layers(snapshot, WorkbenchLocation(location.project_id, location.module_id, case.id)).keys()
        missing.update(set(references(case.request)) & (before - after))
    dataset_removed = bool(
        flow and flow.dataset_id is not None
        and not dataset_accessible(owned_record(db, ApiDataset, owner, flow.dataset_id), location)
    )
    return sorted(missing), dataset_removed


def find_step(flow: ApiWorkspaceScenario, case_id: int, index: int | None) -> dict:
    if index is not None:
        if index < len(flow.steps) and flow.steps[index]['case_id'] == case_id:
            return flow.steps[index]
    else:
        match = next((part for part in flow.steps if part['case_id'] == case_id), None)
        if match is not None:
            return match
    raise ApiError(409, 'API_TEST_TREE_STALE_STEP', '流程步骤已变动，请刷新后重试。')


def insert_step(flow: ApiWorkspaceScenario, step: dict, anchor: TreeAnchor | None, anchor_step: dict | None) -> None:
    if len(flow.steps) >= 30:
        raise ApiError(409, 'API_TEST_FLOW_STEP_LIMIT', '业务流程最多包含 30 个步骤。')
    parts = list(flow.steps)
    index = next((offset for offset, part in enumerate(parts) if part is anchor_step), len(parts))
    if anchor is not None and index < len(parts) and anchor.side == 'after':
        index += 1
    parts.insert(index, step)
    flow.steps = parts


def order_siblings(db: Db, owner: int, node: TreeNode, location: WorkbenchLocation, anchor: TreeAnchor | None) -> None:
    db.flush()
    siblings = [
        (kind, row) for kind, model in (('case', ApiWorkspaceCase), ('flow', ApiWorkspaceScenario))
        for row in db.scalars(select(model).where(
            model.owner_id == owner, model.collection_id == location.project_id, model.folder_id == location.module_id,
            *([ApiWorkspaceCase.flow_id.is_(None)] if kind == 'case' else []),
        )) if row is not node
    ]
    siblings.sort(key=lambda pair: (pair[1].sort_order or 10**9, pair[1].id, pair[0]))
    index = len(siblings)
    if anchor is not None:
        index = next((i for i, pair in enumerate(siblings) if pair[0] == anchor.kind and pair[1].id == anchor.id), -1)
        if index == -1:
            raise ApiError(409, 'API_TEST_TREE_STALE_ANCHOR', '目标节点已变动，请刷新后重试。')
        index += int(anchor.side == 'after')
    siblings.insert(index, ('case' if isinstance(node, ApiWorkspaceCase) else 'flow', node))
    for order, (_, row) in enumerate(siblings, 1):
        row.sort_order = order


def clone_case(
    db: Db, owner: int, source: ApiWorkspaceCase, location: WorkbenchLocation,
    flow: ApiWorkspaceScenario | None, *, suffix: str = '',
) -> ApiWorkspaceCase:
    clone = ApiWorkspaceCase(
        owner_id=owner, name=(source.name[:80 - len(suffix)] + suffix),
        request=deepcopy(source.request), analysis=deepcopy(source.analysis),
        collection_id=location.project_id, folder_id=location.module_id, flow_id=flow.id if flow else None,
    )
    db.add(clone)
    db.flush()
    for row in db.scalars(select(ApiPoolVariable).where(
        ApiPoolVariable.owner_id == owner, ApiPoolVariable.scope_type == 'api', ApiPoolVariable.scope_id == source.id,
    )):
        db.add(ApiPoolVariable(
            owner_id=owner, scope_type='api', scope_id=clone.id, category='默认分类', name=row.name,
            source_type=row.source_type, value=row.value, rule_config=deepcopy(row.rule_config),
            description=row.description, secret=row.secret,
        ))
    return clone


def flow_cases(db: Db, owner: int, flow: ApiWorkspaceScenario) -> list[ApiWorkspaceCase]:
    ids = {step['case_id'] for step in flow.steps}
    by_id = {row.id: row for row in db.scalars(select(ApiWorkspaceCase).where(
        ApiWorkspaceCase.owner_id == owner, ApiWorkspaceCase.id.in_(ids),
    ))}
    if by_id.keys() != ids:
        raise ApiError(409, 'API_TEST_TREE_STALE_STEP', '业务流程里含已失效的接口。')
    return [by_id[step['case_id']] for step in flow.steps]


def set_location(node: TreeNode, location: WorkbenchLocation) -> None:
    node.collection_id, node.folder_id = location.project_id, location.module_id


def move_request(
    db: Db, owner: int, row: ApiWorkspaceCase, details: TreeAction,
    location: WorkbenchLocation, flow: ApiWorkspaceScenario | None,
) -> ApiWorkspaceCase:
    previous_id = details.source_flow_id if details.source_flow_id is not None else row.flow_id
    previous = owned_record(db, ApiWorkspaceScenario, owner, previous_id) if previous_id is not None else None
    part = find_step(previous, row.id, details.source_step_index) if previous else ScenarioStep(case_id=row.id).model_dump(mode='json')
    anchor_step = find_step(flow, details.anchor.id, details.anchor.step_index) if flow and details.anchor else None
    if anchor_step is part:
        return row
    if previous is not None:
        previous.steps = [item for item in previous.steps if item is not part]
    if row.flow_id is not None and row.flow_id != previous_id and (flow is None or flow.id != previous_id):
        check_quota(db, ApiWorkspaceCase, owner, MAX_CASES)
        row = clone_case(db, owner, row, location, flow)
        part = {**part, 'case_id': row.id}
    elif (previous is None or previous is not flow) and (row.flow_id is None or row.flow_id == previous_id):
        set_location(row, location)
        row.flow_id = flow.id if flow else None
    if flow is not None:
        if flow is not previous:
            flow.steps = [item for item in flow.steps if item['case_id'] != row.id or item is anchor_step]
        insert_step(flow, part, details.anchor, anchor_step)
    else:
        order_siblings(db, owner, row, location, details.anchor)
    return row


def tree_change(details: TreeAction, request: Request, db: Db, owner: int, *, copying: bool) -> dict:
    lock_workspace(db, owner)
    model = ApiWorkspaceCase if details.kind == 'case' else ApiWorkspaceScenario
    node = owned_record(db, model, owner, details.id)
    location, flow = destination_for(db, owner, details)
    scoped_cases = [node] if isinstance(node, ApiWorkspaceCase) else flow_cases(db, owner, node)
    missing, drop_dataset = scope_warnings(
        db, owner, scoped_cases, location, node if isinstance(node, ApiWorkspaceScenario) else None,
    )
    result = {'missing_variables': missing, 'dataset_needs_selection': drop_dataset}
    if (missing or drop_dataset) and not details.confirm_missing:
        return {'requires_confirmation': True, **result}

    if isinstance(node, ApiWorkspaceCase):
        if copying:
            check_quota(db, ApiWorkspaceCase, owner, MAX_CASES)
            node = clone_case(db, owner, node, location, flow, suffix=' 副本')
            if flow is None:
                order_siblings(db, owner, node, location, None)
            else:
                insert_step(flow, ScenarioStep(case_id=node.id).model_dump(mode='json'), None, None)
        else:
            node = move_request(db, owner, node, details, location, flow)
    elif copying:
        check_quota(db, ApiWorkspaceScenario, owner, MAX_SCENARIOS)
        count = db.scalar(select(func.count()).select_from(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner)) or 0
        if count + len(scoped_cases) > MAX_CASES:
            raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '复制该业务流程会超过个人接口数量上限。')
        source = node
        node = ApiWorkspaceScenario(
            owner_id=owner, name=source.name[:77] + ' 副本', steps=[], failure_policy=source.failure_policy,
            repeat=source.repeat, dataset_id=None if drop_dataset else source.dataset_id, read_mode=source.read_mode,
        )
        set_location(node, location)
        db.add(node)
        db.flush()
        node.steps = [
            {**deepcopy(step), 'case_id': clone_case(db, owner, case, location, node).id}
            for step, case in zip(source.steps, scoped_cases)
        ]
        order_siblings(db, owner, node, location, None)
    else:
        set_location(node, location)
        if drop_dataset:
            node.dataset_id = None
        for case in scoped_cases:
            if case.flow_id == node.id:
                set_location(case, location)
        order_siblings(db, owner, node, location, details.anchor)

    db.add(AuditLog(user_id=owner, event='api_tree_copied' if copying else 'api_tree_moved',
                    request_id=request.state.request_id))
    db.commit()
    saved = case_record(node) if isinstance(node, ApiWorkspaceCase) else scenario_record(node)
    return {'requires_confirmation': False, 'node': saved, **result}


@router.post('/move', dependencies=[SAME_ORIGIN])
def move_tree_node(details: TreeAction, request: Request, db: Db, session: WorkspaceChange):
    return tree_change(details, request, db, session.user_id, copying=False)


@router.post('/copy', dependencies=[SAME_ORIGIN])
def copy_tree_node(details: TreeAction, request: Request, db: Db, session: WorkspaceChange):
    return tree_change(details, request, db, session.user_id, copying=True)


@router.post('/flow-import', dependencies=[SAME_ORIGIN])
def import_flow_steps(details: FlowImport, request: Request, db: Db, session: WorkspaceChange):
    owner = session.user_id
    lock_workspace(db, owner)
    flow = owned_record(db, ApiWorkspaceScenario, owner, details.flow_id)
    case_ids = list(dict.fromkeys(details.case_ids))
    if len(flow.steps) + len(case_ids) > 30:
        raise ApiError(409, 'API_TEST_FLOW_STEP_LIMIT', '业务流程最多包含 30 个步骤。')
    count = db.scalar(select(func.count()).select_from(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner)) or 0
    if count + len(case_ids) > MAX_CASES:
        raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '引入步骤后将超过个人接口数量上限。')
    cases = [owned_record(db, ApiWorkspaceCase, owner, item) for item in case_ids]
    location = WorkbenchLocation(flow.collection_id, flow.folder_id)
    missing, _ = scope_warnings(db, owner, cases, location)
    if missing and not details.confirm_missing:
        return {'requires_confirmation': True, 'missing_variables': missing}
    added = [ScenarioStep(case_id=clone_case(db, owner, row, location, flow).id).model_dump(mode='json') for row in cases]
    flow.steps = [*flow.steps, *added]
    db.add(AuditLog(user_id=owner, event='api_flow_steps_imported', request_id=request.state.request_id))
    db.commit()
    return {'requires_confirmation': False, 'flow': scenario_record(flow)}
