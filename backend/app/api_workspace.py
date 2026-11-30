from datetime import timedelta, timezone
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field
from sqlalchemy import func, or_, select, update

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN, require_csrf
from .api_execution import execute_request
from .api_import import ImportFormatError, parse_import
from .api_lab_models import ApiCollection
from .api_lab_store import (
    EnvironmentContext, check_quota, environment_context, lock_workspace, owned_folder, owned_record, with_public_overrides,
)
from .api_testing import DemoRunRoute, TestRunResult
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceRun, ApiWorkspaceScenario
from .api_workspace_schemas import (
    CaseInput, CaseRecord, DebugRequest, DRAFT_TARGET, Extraction, ImportInput, ImportResult, JsonScalar, RunRecord,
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
    timeout_ms: int = Field(default=45_000, strict=True, ge=250, le=60_000)
    variables: dict[VariableName, JsonScalar] = Field(default_factory=dict, max_length=24, repr=False)


class DebugInput(ExecutionInput):
    request: DebugRequest
    public_read: bool = Field(default=False, strict=True)
    local_send: bool = Field(default=False, strict=True)


class AdoptCasesInput(InputSchema):
    cases: list[CaseInput] = Field(min_length=1, max_length=24)


def require_workspace_change(request: Request, session: CurrentSession) -> UserSession:
    require_csrf(request, request.cookies[COOKIE_NAME])
    return session


WorkspaceChange = Annotated[UserSession, Depends(require_workspace_change)]


def case_record(row: ApiWorkspaceCase) -> CaseRecord:
    return CaseRecord(
        id=row.id, name=row.name, request=row.request, collection_id=row.collection_id, folder_id=row.folder_id, analysis=row.analysis,
        last_status=row.last_status, last_run_at=row.last_run_at.replace(tzinfo=timezone.utc) if row.last_run_at else None,
    )


def scenario_record(row: ApiWorkspaceScenario) -> ScenarioRecord:
    return ScenarioRecord(id=row.id, name=row.name, steps=row.steps, failure_policy=row.failure_policy)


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
        raise ApiError(404, "API_TEST_WORKSPACE_NOT_FOUND", "场景中的某个接口用例不存在。")
    return cases


class PlannedStep(InputSchema):
    case_id: WorkspaceId | None = None
    name: str
    request: WorkspaceRequest
    extract: list[Extraction] = Field(default_factory=list)


def plan_step(case: CaseRecord, step: ScenarioStep) -> PlannedStep:
    rules = [Extraction(name=name, source='json', field=path) for name, path in step.extract.items()]
    rules.extend(Extraction(name=name, source='header', field=header) for name, header in step.extract_headers.items())
    rules.extend(step.extraction_rules)
    return PlannedStep(case_id=case.id, name=case.name, request=case.request, extract=rules)


def plan_scenario(db: Db, owner_id: int, scenario: ScenarioRecord) -> list[PlannedStep]:
    cases = read_step_cases(db, owner_id, scenario.steps)
    return [plan_step(cases[step.case_id], step) for step in scenario.steps]


def update_case_outcome(db: Db, owner_id: int, case_id: int | None, result: TestRunResult, finished_at) -> None:
    if case_id is not None:
        db.execute(update(ApiWorkspaceCase).where(
            ApiWorkspaceCase.id == case_id, ApiWorkspaceCase.owner_id == owner_id,
            or_(ApiWorkspaceCase.last_run_at.is_(None), ApiWorkspaceCase.last_run_at <= finished_at),
        ).values(last_status=result.status, last_run_at=finished_at))


OUTCOME_RANK = {'completed': 0, 'passed': 1, 'failed': 2, 'error': 3}


def save_run(
    db: Db, owner_id: int, name: str, steps: list[PlannedStep], details: ExecutionInput, request_id: str,
    *, case_id: int | None = None, scenario_id: int | None = None, failure_policy: str = 'stop',
    public_read: bool = False, local_send: bool = False,
) -> RunRecord:
    environment = EnvironmentContext(None, '公开 URL', {}) if public_read else environment_context(db, owner_id, details.environment_id)
    db.rollback()
    deadline = monotonic() + details.timeout_ms / 1000
    variables = with_public_overrides(environment.variables, details.variables, '临时输入')
    results = []
    status: RunStatus = 'completed'
    for step in steps:
        remaining = deadline - monotonic()
        if remaining <= 0:
            result = TestRunResult(status='error', duration_ms=0, error='执行总时限已到，本步骤未发送。')
        else:
            result, extracted = execute_request(step.request, owner_id, environment, variables,
                                                extractions=tuple(step.extract), remaining_seconds=remaining,
                                                public_read=public_read, local_send=local_send)
            variables.update(extracted)
        results.append(RunStep(case_id=step.case_id, name=step.name, result=result))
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
    return run_record(run)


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


def case_location(db: Db, owner_id: int, details: CaseInput) -> tuple[int | None, int | None]:
    if details.folder_id is not None:
        folder = owned_folder(db, owner_id, details.folder_id)
        if details.collection_id is not None and details.collection_id != folder.collection_id:
            raise ApiError(422, 'API_TEST_FOLDER_COLLECTION_MISMATCH', '目录不属于所选集合。')
        return folder.collection_id, folder.id
    if details.collection_id is not None:
        owned_record(db, ApiCollection, owner_id, details.collection_id)
    return details.collection_id, None


@router.post("/cases", status_code=201, dependencies=[SAME_ORIGIN])
def add_case(details: CaseInput, db: Db, session: WorkspaceChange) -> CaseRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiWorkspaceCase, owner_id, MAX_CASES)
    collection, folder = case_location(db, owner_id, details)
    row = ApiWorkspaceCase(owner_id=owner_id, name=details.name, request=details.request.model_dump(mode="json"),
                           analysis=details.analysis.model_dump(mode='json') if details.analysis else None,
                           collection_id=collection, folder_id=folder)
    db.add(row)
    db.commit()
    return case_record(row)


@router.post('/cases/adopt', status_code=201, dependencies=[SAME_ORIGIN])
def adopt_cases(details: AdoptCasesInput, db: Db, session: WorkspaceChange) -> list[CaseRecord]:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    existing = list(db.scalars(select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id)))
    adopted = []
    for case in details.cases:
        collection, folder = case_location(db, owner_id, case)
        config = case.request.model_dump(mode='json')
        analysis = case.analysis.model_dump(mode='json') if case.analysis else None
        row = next((item for item in existing if item.name == case.name
                    and item.collection_id == collection and item.folder_id == folder
                    and {**item.request, 'origin': item.request.get('origin')} == config), None)
        if row is None:
            if len(existing) >= MAX_CASES:
                raise ApiError(409, 'API_TEST_WORKSPACE_LIMIT', '采纳后将超过个人用例数量上限。')
            row = ApiWorkspaceCase(owner_id=owner_id, name=case.name, request=config, analysis=analysis,
                                   collection_id=collection, folder_id=folder)
            db.add(row)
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
    row.collection_id, row.folder_id = case_location(db, owner_id, details)
    db.commit()
    return case_record(row)


@router.delete("/cases/{case_id}", status_code=204, dependencies=[SAME_ORIGIN])
def delete_case(case_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiWorkspaceCase, owner_id, case_id)
    steps = db.scalars(select(ApiWorkspaceScenario.steps).where(ApiWorkspaceScenario.owner_id == owner_id))
    if any(step["case_id"] == case_id for sequence in steps for step in sequence):
        raise ApiError(409, "API_TEST_CASE_IN_SCENARIO", "此用例仍在场景中使用，请先移除关联步骤。")
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.post("/scenarios", status_code=201, dependencies=[SAME_ORIGIN])
def add_scenario(details: ScenarioInput, db: Db, session: WorkspaceChange) -> ScenarioRecord:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    check_quota(db, ApiWorkspaceScenario, owner_id, MAX_SCENARIOS)
    read_step_cases(db, owner_id, details.steps)
    row = ApiWorkspaceScenario(
        owner_id=owner_id, name=details.name, steps=[step.model_dump(mode="json") for step in details.steps],
        failure_policy=details.failure_policy,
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
    step = PlannedStep(name=name, request=details.request)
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
        or config.body_mode not in {'none', 'json'}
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