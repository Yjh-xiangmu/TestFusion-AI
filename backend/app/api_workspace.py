from datetime import timedelta, timezone
from time import monotonic, sleep
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field
from sqlalchemy import func, or_, select, update

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN, require_csrf
from .api_execution import ExecutionScope, execute_request
from .api_headers import header_snapshot
from .api_import import ImportFormatError, parse_import
from .api_lab_models import ApiDataset
from .api_lab_store import (
    EnvironmentContext, ScopedValue, check_quota, environment_context, lock_workspace, owned_record,
)
from .api_scope import WorkbenchLocation, dataset_usable, owned_location, pool_snapshot
from .api_testing import DemoRunRoute, TestRunResult
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceRun, ApiWorkspaceScenario
from .api_workspace_schemas import (
    CaseInput, CaseRecord, DebugRequest, DRAFT_TARGET, Extraction, ImportInput, ImportResult, JsonScalar, LiveExtraction,
    MAX_HTTP_REQUEST_TIMEOUT_MS, RunRecord,
    RunStatus, RunStep, ScenarioInput, ScenarioRecord, ScenarioStep, VARIABLE, VariableName, Workspace, WorkspaceId,
    WorkspaceRequest, is_secret_key,
)
from .config import get_settings
from .db import utc_now
from .models import AuditLog, UserSession
from .schemas import InputSchema
from .security import API_PREFIX, COOKIE_NAME


MAX_CASES = 100
MAX_SCENARIOS = 30
RECENT_RUNS = 30
PUBLIC_READ_EVENT = 'api_public_read'
LOCAL_SEND_EVENT = 'api_local_send'
PUBLIC_READ_HEADERS = {
    'accept', 'accept-language', 'cache-control', 'content-type', 'pragma', 'user-agent',
    'dnt', 'priority', 'sec-ch-ua', 'sec-ch-ua-mobile', 'sec-ch-ua-platform',
    'sec-fetch-dest', 'sec-fetch-mode', 'sec-fetch-site', 'sec-fetch-user', 'sec-gpc', 'upgrade-insecure-requests',
}
StoredId = Annotated[int, Path(ge=1, le=2**53 - 1)]


class WorkspaceRoute(DemoRunRoute):
    max_request_bytes = 128 * 1024


class ImportRoute(WorkspaceRoute):
    max_request_bytes = 512 * 1024


router = APIRouter(prefix=f"{API_PREFIX}/api-tests", route_class=WorkspaceRoute, tags=["api-tests"])


class ExecutionInput(InputSchema):
    environment_id: WorkspaceId | None = None
    timeout_ms: int = Field(default=MAX_HTTP_REQUEST_TIMEOUT_MS, strict=True, ge=250, le=MAX_HTTP_REQUEST_TIMEOUT_MS)
    variables: dict[VariableName, JsonScalar] = Field(default_factory=dict, max_length=24, repr=False)


class DebugInput(ExecutionInput):
    request: DebugRequest
    public_read: bool = Field(default=False, strict=True)
    local_send: bool = Field(default=False, strict=True)
    case_id: WorkspaceId | None = None
    collection_id: WorkspaceId | None = None
    folder_id: WorkspaceId | None = None


class AdoptCasesInput(InputSchema):
    cases: list[CaseInput] = Field(min_length=1, max_length=24)


def require_workspace_change(request: Request, session: CurrentSession) -> UserSession:
    require_csrf(request, request.cookies[COOKIE_NAME])
    return session


WorkspaceChange = Annotated[UserSession, Depends(require_workspace_change)]


def case_record(row: ApiWorkspaceCase) -> CaseRecord:
    return CaseRecord(
        id=row.id, name=row.name, request=row.request, collection_id=row.collection_id, folder_id=row.folder_id,
        flow_id=row.flow_id, sort_order=row.sort_order or 0, analysis=row.analysis,
        last_status=row.last_status, last_run_at=row.last_run_at.replace(tzinfo=timezone.utc) if row.last_run_at else None,
    )


def scenario_record(row: ApiWorkspaceScenario) -> ScenarioRecord:
    return ScenarioRecord(
        id=row.id, name=row.name, steps=row.steps, failure_policy=row.failure_policy,
        collection_id=row.collection_id, folder_id=row.folder_id, sort_order=row.sort_order or 0,
        repeat=row.repeat or 1, dataset_id=row.dataset_id, read_mode=row.read_mode,
    )


def run_record(row: ApiWorkspaceRun) -> RunRecord:
    return RunRecord(
        id=row.id, case_id=row.case_id, scenario_id=row.scenario_id, name=row.name, environment_name=row.environment_name,
        created_at=row.created_at.replace(tzinfo=timezone.utc), status=row.status, steps=row.steps,
    )


def read_step_cases(db: Db, owner_id: int, steps: list[ScenarioStep]) -> dict[int, CaseRecord]:
    ids = {step.case_id for step in steps}
    rows = db.scalars(select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id, ApiWorkspaceCase.id.in_(ids)))
    cases = {row.id: case_record(row) for row in rows}
    if cases.keys() != ids:
        raise ApiError(404, "API_TEST_WORKSPACE_NOT_FOUND", "业务流程中的某个接口已失效。")
    return cases


class PlannedStep(InputSchema):
    case_id: WorkspaceId | None = None
    name: str
    request: WorkspaceRequest
    extract: list[Extraction] = Field(default_factory=list)
    collection_id: WorkspaceId | None = None
    folder_id: WorkspaceId | None = None
    enabled: bool = True
    wait_ms: int = Field(default=0, ge=0, le=10_000)
    scenario_id: WorkspaceId | None = None

    @property
    def location(self) -> WorkbenchLocation:
        return WorkbenchLocation(self.collection_id, self.folder_id, self.case_id)


def plan_step(case: CaseRecord, step: ScenarioStep) -> PlannedStep:
    rules = [Extraction(name=name, source='json', field=path) for name, path in step.extract.items()]
    rules.extend(Extraction(name=name, source='header', field=header) for name, header in step.extract_headers.items())
    rules.extend(step.extraction_rules)
    return PlannedStep(
        case_id=case.id, name=case.name, request=case.request, extract=rules, enabled=step.enabled, wait_ms=step.wait_ms,
        collection_id=case.collection_id, folder_id=case.folder_id,
    )


def plan_scenario(db: Db, owner_id: int, scenario: ScenarioRecord) -> list[PlannedStep]:
    cases = read_step_cases(db, owner_id, scenario.steps)
    return [
        plan_step(cases[step.case_id], step).model_copy(update={'scenario_id': scenario.id})
        for step in scenario.steps
    ]


def update_case_outcome(db: Db, owner_id: int, case_id: int | None, result: TestRunResult, finished_at) -> None:
    if case_id is not None and not result.skipped:
        db.execute(update(ApiWorkspaceCase).where(
            ApiWorkspaceCase.id == case_id, ApiWorkspaceCase.owner_id == owner_id,
            or_(ApiWorkspaceCase.last_run_at.is_(None), ApiWorkspaceCase.last_run_at <= finished_at),
        ).values(last_status=result.status, last_run_at=finished_at))


OUTCOME_RANK = {'completed': 0, 'passed': 1, 'failed': 2, 'error': 3}


def visible_extractions(
    step: PlannedStep, extracted: dict[str, ScopedValue], step_number: int, scenario_id: int | None,
) -> list[LiveExtraction]:
    rules = {rule.name: rule for rule in (*step.request.extract, *step.extract)}
    return [
        LiveExtraction(
            name=name, value=item.value, case_id=step.case_id, scenario_id=scenario_id,
            collection_id=step.collection_id, folder_id=step.folder_id, origin=item.origin, target_id=item.target_id,
            step=step_number, field=rules[name].field, source=rules[name].source, secret=item.secret,
        )
        for name, item in extracted.items() if item.visible and name in rules
    ]


def save_run(
    db: Db, owner_id: int, name: str, steps: list[PlannedStep], details: ExecutionInput, request_id: str,
    *, case_id: int | None = None, scenario_id: int | None = None, failure_policy: str = 'stop',
    public_read: bool = False, local_send: bool = False,
) -> RunRecord:
    if not steps:
        raise ApiError(422, 'API_TEST_FLOW_EMPTY', '请先在业务流程中加入接口步骤。')
    environment = EnvironmentContext(None, '公开 URL', {}) if public_read else environment_context(db, owner_id, details.environment_id)
    pools = pool_snapshot(db, owner_id, [step.location for step in steps]) if not public_read else {}
    headers_map = header_snapshot(db, owner_id, [step.location for step in steps]) if not public_read else {}
    db.rollback()
    deadline = monotonic() + details.timeout_ms / 1000
    overrides = {
        name: ScopedValue(value, is_secret_key(name) or bool(environment.variables.get(name) and environment.variables[name].secret),
                          '临时输入', environment.target_id)
        for name, value in details.variables.items()
    }
    upstream: dict[str, ScopedValue] = {}
    live = []
    results = []
    status: RunStatus = 'completed'
    for step_number, step in enumerate(steps, 1):
        remaining = deadline - monotonic()
        waited = 0
        if not step.enabled:
            result = TestRunResult(status='completed', duration_ms=0, skipped=True)
        elif remaining <= 0:
            result = TestRunResult(status='error', duration_ms=0, error='执行总时限已到，本步骤未发送。')
        else:
            if step.wait_ms:
                begin = monotonic()
                sleep(min(remaining, step.wait_ms / 1000))
                waited = round((monotonic() - begin) * 1000)
            result, extracted = execute_request(
                step.request, owner_id, environment, environment.variables,
                extractions=tuple(step.extract), remaining_seconds=deadline - monotonic(),
                public_read=public_read, local_send=local_send,
                scope=ExecutionScope(
                    pools, step.location, upstream, overrides,
                    propagate_private=scenario_id is not None, headers=headers_map,
                ),
            )
            result.wait_ms = waited
            upstream.update(extracted)
            live.extend(visible_extractions(step, extracted, step_number, scenario_id))
        results.append(RunStep(case_id=step.case_id, name=step.name, result=result,
                               step_number=step_number, wait_ms=waited, skipped=result.skipped))
        if OUTCOME_RANK[result.status] > OUTCOME_RANK[status]:
            status = result.status
        if remaining <= 0 or (result.status in {'failed', 'error'} and failure_policy == 'stop'):
            break
    run = ApiWorkspaceRun(
        owner_id=owner_id, name=name, case_id=case_id, scenario_id=scenario_id,
        environment_name=environment.name, status=status, steps=[step.model_dump(mode="json") for step in results],
    )
    db.add(run)
    db.add(AuditLog(user_id=owner_id, event='api_workbench_run', request_id=request_id))
    finished_at = utc_now()
    for step in results:
        update_case_outcome(db, owner_id, step.case_id, step.result, finished_at)
    db.commit()
    return run_record(run).model_copy(update={'live_extractions': live})


@router.get("/workspace")
def get_workspace(db: Db, session: CurrentSession) -> Workspace:
    owner_id = session.user_id
    cases = db.scalars(select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id).order_by(ApiWorkspaceCase.id.desc()))
    scenarios = db.scalars(select(ApiWorkspaceScenario).where(ApiWorkspaceScenario.owner_id == owner_id).order_by(ApiWorkspaceScenario.id.desc()))
    runs = db.scalars(
        select(ApiWorkspaceRun).where(ApiWorkspaceRun.owner_id == owner_id).order_by(ApiWorkspaceRun.id.desc()).limit(RECENT_RUNS)
    )
    return Workspace(
        cases=[case_record(row) for row in cases], scenarios=[scenario_record(row) for row in scenarios],
        runs=[run_record(row) for row in runs],
    )


@router.get('/runs')
def list_workspace_runs(
    db: Db, session: CurrentSession,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> list[RunRecord]:
    query = select(ApiWorkspaceRun).where(ApiWorkspaceRun.owner_id == session.user_id)
    if before is not None:
        query = query.where(ApiWorkspaceRun.id < before)
    return [run_record(row) for row in db.scalars(query.order_by(ApiWorkspaceRun.id.desc()).limit(RECENT_RUNS))]


def case_destination(
    db: Db, owner_id: int, details: CaseInput,
) -> tuple[WorkbenchLocation, ApiWorkspaceScenario | None]:
    if details.flow_id is not None:
        flow = owned_record(db, ApiWorkspaceScenario, owner_id, details.flow_id)
        if (details.collection_id is not None and details.collection_id != flow.collection_id
                or details.folder_id is not None and details.folder_id != flow.folder_id):
            raise ApiError(422, 'API_TEST_FLOW_LOCATION', '该流程与所选项目或模块不匹配。')
        return WorkbenchLocation(flow.collection_id, flow.folder_id), flow
    return owned_location(db, owner_id, details.collection_id, details.folder_id), None


def add_flow_step(flow: ApiWorkspaceScenario, case_id: int) -> None:
    if len(flow.steps) >= 30:
        raise ApiError(409, 'API_TEST_FLOW_STEP_LIMIT', '业务流程最多包含 30 个步骤。')
    flow.steps = [*flow.steps, ScenarioStep(case_id=case_id).model_dump(mode='json')]


@router.post("/cases", status_code=201, dependencies=[SAME_ORIGIN])
def add_case(details: CaseInput, db: Db, session: WorkspaceChange) -> CaseRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiWorkspaceCase, owner_id, MAX_CASES)
    location, flow = case_destination(db, owner_id, details)
    row = ApiWorkspaceCase(owner_id=owner_id, name=details.name, request=details.request.model_dump(mode="json"),
                           analysis=details.analysis.model_dump(mode='json') if details.analysis else None,
                           collection_id=location.project_id, folder_id=location.module_id, flow_id=flow.id if flow else None)
    db.add(row)
    if flow is not None:
        db.flush()
        add_flow_step(flow, row.id)
    db.commit()
    return case_record(row)


@router.post('/cases/adopt', status_code=201, dependencies=[SAME_ORIGIN])
def adopt_cases(details: AdoptCasesInput, db: Db, session: WorkspaceChange) -> list[CaseRecord]:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    existing = list(db.scalars(select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id)))
    adopted = []
    for case in details.cases:
        location, flow = case_destination(db, owner_id, case)
        config = case.request.model_dump(mode='json')
        analysis = case.analysis.model_dump(mode='json') if case.analysis else None
        row = next((item for item in existing if item.name == case.name
                    and item.collection_id == location.project_id and item.folder_id == location.module_id
                    and item.flow_id == case.flow_id
                    and WorkspaceRequest.model_validate(item.request).model_dump(mode='json') == config), None)
        if row is None:
            if len(existing) >= MAX_CASES:
                raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '采纳后将超过个人用例数量上限。')
            row = ApiWorkspaceCase(owner_id=owner_id, name=case.name, request=config, analysis=analysis,
                                   collection_id=location.project_id, folder_id=location.module_id, flow_id=case.flow_id)
            db.add(row)
            if flow is not None:
                db.flush()
                add_flow_step(flow, row.id)
            existing.append(row)
        elif row.analysis is None and analysis is not None:
            row.analysis = analysis
        adopted.append(row)
    db.commit()
    return [case_record(row) for row in adopted]


@router.put("/cases/{case_id}", dependencies=[SAME_ORIGIN])
def update_case(case_id: StoredId, details: CaseInput, db: Db, session: WorkspaceChange) -> CaseRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiWorkspaceCase, owner_id, case_id)
    row.name = details.name
    row.request = details.request.model_dump(mode="json")
    if 'analysis' in details.model_fields_set:
        row.analysis = details.analysis.model_dump(mode='json') if details.analysis else None
    if 'flow_id' in details.model_fields_set and details.flow_id != row.flow_id:
        raise ApiError(409, 'API_TEST_TREE_MOVE_REQUIRED', '请通过左侧树移动流程里的接口。')
    if row.flow_id is None:
        location, _ = case_destination(db, owner_id, details)
        row.collection_id, row.folder_id = location.project_id, location.module_id
    db.commit()
    return case_record(row)


@router.delete("/cases/{case_id}", status_code=204, dependencies=[SAME_ORIGIN])
def delete_case(case_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiWorkspaceCase, owner_id, case_id)
    flows = db.scalars(select(ApiWorkspaceScenario).where(ApiWorkspaceScenario.owner_id == owner_id))
    for flow in flows:
        if any(step['case_id'] == case_id for step in flow.steps):
            if row.flow_id != flow.id:
                raise ApiError(409, 'API_TEST_CASE_IN_SCENARIO', '此接口仍在其他业务流程中使用，请先移除关联步骤。')
            flow.steps = [step for step in flow.steps if step['case_id'] != case_id]
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.post("/scenarios", status_code=201, dependencies=[SAME_ORIGIN])
def add_scenario(details: ScenarioInput, db: Db, session: WorkspaceChange) -> ScenarioRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiWorkspaceScenario, owner_id, MAX_SCENARIOS)
    read_step_cases(db, owner_id, details.steps)
    location = owned_location(db, owner_id, details.collection_id, details.folder_id)
    if details.dataset_id is not None:
        dataset_usable(owned_record(db, ApiDataset, owner_id, details.dataset_id), [location])
    row = ApiWorkspaceScenario(
        owner_id=owner_id, name=details.name, steps=[step.model_dump(mode="json") for step in details.steps],
        failure_policy=details.failure_policy, collection_id=location.project_id, folder_id=location.module_id,
        dataset_id=details.dataset_id, repeat=details.repeat, read_mode=details.read_mode,
    )
    db.add(row)
    db.commit()
    return scenario_record(row)


@router.put("/scenarios/{scenario_id}", dependencies=[SAME_ORIGIN])
def update_scenario(scenario_id: StoredId, details: ScenarioInput, db: Db, session: WorkspaceChange) -> ScenarioRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiWorkspaceScenario, owner_id, scenario_id)
    read_step_cases(db, owner_id, details.steps)
    row.name = details.name
    row.steps = [step.model_dump(mode="json") for step in details.steps]
    row.failure_policy = details.failure_policy
    if {'collection_id', 'folder_id'} & details.model_fields_set:
        location = owned_location(db, owner_id, details.collection_id, details.folder_id)
        if (row.collection_id, row.folder_id) != (location.project_id, location.module_id):
            raise ApiError(409, 'API_TEST_TREE_MOVE_REQUIRED', '请通过左侧树移动业务流程。')
    for field in ('dataset_id', 'repeat', 'read_mode'):
        if field in details.model_fields_set:
            setattr(row, field, getattr(details, field))
    if row.dataset_id is not None:
        dataset_usable(owned_record(db, ApiDataset, owner_id, row.dataset_id), [
            WorkbenchLocation(row.collection_id, row.folder_id),
        ])
    case_ids = {step.case_id for step in details.steps}
    for case in db.scalars(select(ApiWorkspaceCase).where(
        ApiWorkspaceCase.owner_id == owner_id, ApiWorkspaceCase.flow_id == scenario_id,
    )):
        if case.id not in case_ids:
            case.flow_id = None
    db.commit()
    return scenario_record(row)


@router.delete("/scenarios/{scenario_id}", status_code=204, dependencies=[SAME_ORIGIN])
def delete_scenario(scenario_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiWorkspaceScenario, owner_id, scenario_id)
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.post("/cases/{case_id}/run", dependencies=[SAME_ORIGIN])
def run_case(
    case_id: StoredId, request: Request, db: Db, session: WorkspaceChange, details: ExecutionInput | None = None,
) -> RunRecord:
    owner_id = session.user_id
    case = case_record(owned_record(db, ApiWorkspaceCase, owner_id, case_id))
    return save_run(db, owner_id, case.name, [plan_step(case, ScenarioStep(case_id=case_id))],
                    details or ExecutionInput(), request.state.request_id, case_id=case_id)


@router.post("/scenarios/{scenario_id}/run", dependencies=[SAME_ORIGIN])
def run_scenario(
    scenario_id: StoredId, request: Request, db: Db, session: WorkspaceChange, details: ExecutionInput | None = None,
) -> RunRecord:
    owner_id = session.user_id
    scenario = scenario_record(owned_record(db, ApiWorkspaceScenario, owner_id, scenario_id))
    return save_run(db, owner_id, scenario.name, plan_scenario(db, owner_id, scenario),
                    details or ExecutionInput(), request.state.request_id, scenario_id=scenario_id,
                    failure_policy=scenario.failure_policy)


@router.post('/debug', dependencies=[SAME_ORIGIN])
def debug_request(details: DebugInput, request: Request, db: Db, session: WorkspaceChange) -> RunRecord:
    details.timeout_ms = min(details.timeout_ms, details.request.timeout_ms)
    if details.local_send:
        if not local_send_available(request) or request.headers.get('origin') not in get_settings().allowed_origins:
            raise ApiError(403, 'API_LOCAL_SEND_DISABLED', '直接发送仅在本机工作台开启。')
        if details.request.origin is None or details.environment_id is not None or details.public_read:
            raise ApiError(422, 'API_LOCAL_SEND_INVALID', '手动发送请填写完整的 HTTP 或 HTTPS 地址。')
        reserve_direct_send(db, session.user_id, request.state.request_id, LOCAL_SEND_EVENT)
    elif details.public_read:
        validate_public_read(details)
        reserve_direct_send(db, session.user_id, request.state.request_id, PUBLIC_READ_EVENT)
    origin = details.request.origin if details.local_send or details.public_read else ''
    name = f'{details.request.method} {origin or ""}{details.request.path}'[:80]
    owner_id = session.user_id
    if details.case_id is not None:
        case = owned_record(db, ApiWorkspaceCase, owner_id, details.case_id)
        location = WorkbenchLocation(case.collection_id, case.folder_id, case.id)
    else:
        location = owned_location(db, owner_id, details.collection_id, details.folder_id)
    step = PlannedStep(
        name=name, request=details.request, case_id=location.case_id,
        collection_id=location.project_id, folder_id=location.module_id,
    )
    return save_run(db, session.user_id, name, [step], details, request.state.request_id,
                    public_read=details.public_read, local_send=details.local_send)


def local_send_available(request: Request) -> bool:
    return bool(request.client and request.client.host in {'127.0.0.1', '::1'}
                and get_settings().api_test_local_send_enabled)


def validate_public_read(details: DebugInput) -> None:
    if not get_settings().api_test_public_read_enabled:
        raise ApiError(403, 'API_PUBLIC_READ_DISABLED', '当前部署未开启公开地址直接访问。')
    config = details.request
    if (details.environment_id is not None or details.variables or config.target_id != DRAFT_TARGET
        or config.origin is None or config.method not in {'GET', 'HEAD'} or config.auth.kind != 'none' or config.cookies
        or config.body_mode not in {'none', 'json'} or config.pre_script
        or VARIABLE.search(config.path)
        or any(VARIABLE.search(item.value) or is_secret_key(item.name) for item in [*config.headers, *config.query])):
        raise ApiError(422, 'API_PUBLIC_READ_INVALID', '直接发送支持公开地址的匿名 GET 或 HEAD。鉴权、变量及其他方法使用授权测试目标。')
    if any(header.name.lower() not in PUBLIC_READ_HEADERS for header in config.headers):
        raise ApiError(422, 'API_PUBLIC_READ_HEADER', '当前是公开只读访问，请从本机工作台发送带自定义请求头的请求。')


def reserve_direct_send(db: Db, owner_id: int, request_id: str, event: str) -> None:
    lock_workspace(db, owner_id)
    threshold = utc_now() - timedelta(minutes=1)
    count = db.scalar(select(func.count()).select_from(AuditLog).where(
        AuditLog.user_id == owner_id, AuditLog.event.in_((LOCAL_SEND_EVENT, PUBLIC_READ_EVENT)), AuditLog.created_at >= threshold,
    )) or 0
    limit = 120 if event == LOCAL_SEND_EVENT else 12
    if count >= limit:
        code = 'API_PUBLIC_READ_LIMIT' if event == PUBLIC_READ_EVENT else 'API_LOCAL_SEND_LIMIT'
        raise ApiError(429, code, '发送过于频繁，请稍后再试。')
    db.add(AuditLog(user_id=owner_id, event=event, request_id=request_id))
    db.commit()


def import_requests(details: ImportInput, _: WorkspaceChange) -> ImportResult:
    try:
        return parse_import(details)
    except ImportFormatError:
        raise ApiError(422, "API_TEST_IMPORT_INVALID", "未识别出可用的请求，请检查导入格式。") from None


router.add_api_route(
    "/import", import_requests, methods=["POST"], dependencies=[SAME_ORIGIN], route_class_override=ImportRoute,
)
