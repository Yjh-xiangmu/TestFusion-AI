from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timezone
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field, model_validator
from sqlalchemy import func, select

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_execution import RequestPreparationError, RequestVariables, SECRET_TEXT
from .api_headers import PoolHeaderDefinition, active_inherited_headers, header_snapshot
from .api_lab_models import ApiBatchJob, ApiBatchResult, ApiCollection, ApiDataset, ApiRegressionTemplate
from .api_lab_store import (
    EnvironmentContext, ScopedValue, allowed_workbench_targets, check_quota, environment_context,
    lock_workspace, owned_record, target_for_request, with_public_overrides,
)
from .api_live_values import read_live_values
from .api_sandbox import SandboxError, script_variables
from .api_scope import PoolDefinition, ScopeKey, dataset_usable, iteration_rows, pool_snapshot, resolve_pool
from .api_targets import ExecutionTarget, TargetPolicyError, resolve_local_send
from .api_workspace import (
    PlannedStep, StoredId, WorkspaceChange, WorkspaceRoute, case_record, plan_scenario, plan_step, scenario_record,
)
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceScenario
from .api_workspace_schemas import (
    ApiKeyAuth, BasicAuth, BearerAuth, DRAFT_TARGET, DatasetReadMode, JsonScalar, ScenarioStep, VARIABLE,
    WorkspaceId, WorkspaceName, WorkspaceRequest, assert_no_literal_secrets, is_secret_key,
)
from .config import get_settings
from .db import utc_now
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests/jobs', tags=['api-tests'], route_class=WorkspaceRoute)
ACTIVE_JOB_STATUSES = {'queued', 'running'}
MAX_BATCH_REQUESTS = 200
MAX_TEMPLATES = 50
VARIABLE_FIELDS = {'path', 'query', 'headers', 'auth', 'cookies', 'json_body', 'form_body', 'raw_body'}


class BatchInput(InputSchema):
    name: WorkspaceName
    case_ids: list[WorkspaceId] = Field(default_factory=list, max_length=30)
    collection_id: WorkspaceId | None = None
    scenario_id: WorkspaceId | None = None
    dataset_id: WorkspaceId | None = None
    environment_id: WorkspaceId | None = None
    failure_policy: Literal['stop', 'continue'] = 'stop'
    timeout_seconds: int = Field(default=300, strict=True, ge=1, le=600)
    repeat: int = Field(default=1, strict=True, ge=1, le=100)
    read_mode: DatasetReadMode | None = None
    loop: bool = False

    @model_validator(mode='after')
    def validate_source(self):
        if sum([bool(self.case_ids), self.collection_id is not None, self.scenario_id is not None]) != 1:
            raise ValueError('select exactly one collection, scenario, or list of cases')
        if len(self.case_ids) != len(set(self.case_ids)):
            raise ValueError('duplicate case IDs')
        return self


@dataclass(frozen=True)
class StepCheck:
    number: int
    step: PlannedStep
    target: ExecutionTarget
    names: set[str]
    path_names: set[str]
    credential_names: set[str]
    outputs: dict[str, ScopedValue]
    script_writes: set[str]


def timestamp(value):
    return value.replace(tzinfo=timezone.utc) if value else None


def job_counts(db: Db, job_ids: list[int]) -> dict[int, dict[str, int]]:
    if not job_ids:
        return {}
    rows = db.execute(select(ApiBatchResult.job_id, ApiBatchResult.status, func.count()).where(
        ApiBatchResult.job_id.in_(job_ids),
    ).group_by(ApiBatchResult.job_id, ApiBatchResult.status))
    counts = {}
    for job_id, status, count in rows:
        counts.setdefault(job_id, {})[status] = count
    return counts


def job_view(row: ApiBatchJob, counts: dict[str, int]) -> dict:
    return {
        'id': row.id, 'name': row.name, 'status': row.status, 'cancel_requested': row.cancel_requested,
        'environment_name': row.environment_name, 'dataset_name': row.dataset_name, 'failure_policy': row.failure_policy,
        'timeout_seconds': row.remaining_timeout_seconds, 'total': row.total, 'finished_steps': sum(counts.values()),
        'counts': counts, 'created_at': timestamp(row.created_at), 'started_at': timestamp(row.started_at),
        'finished_at': timestamp(row.finished_at), 'message': row.message,
    }


def result_view(row: ApiBatchResult, live_owner: int | None = None) -> dict:
    result = {
        'row_number': row.row_number, 'step_number': row.step_number, 'case_id': row.case_id, 'name': row.name,
        'created_at': timestamp(row.created_at), 'result': row.evidence,
    }
    if live_owner is not None:
        result['live_extractions'] = read_live_values(live_owner, row.live_values, row.created_at)
    return result


def results_for(db: Db, job_id: int, offset: int = 0, limit: int = MAX_BATCH_REQUESTS):
    return list(db.scalars(select(ApiBatchResult).where(ApiBatchResult.job_id == job_id).order_by(
        ApiBatchResult.row_number, ApiBatchResult.step_number,
    ).offset(offset).limit(limit)))


def select_steps(db: Db, owner_id: int, details: BatchInput) -> list[PlannedStep]:
    if details.scenario_id is not None:
        scenario = scenario_record(owned_record(db, ApiWorkspaceScenario, owner_id, details.scenario_id))
        return plan_scenario(db, owner_id, scenario)

    query = select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id)
    if details.collection_id is not None:
        owned_record(db, ApiCollection, owner_id, details.collection_id)
        cases = list(db.scalars(query.where(
            ApiWorkspaceCase.collection_id == details.collection_id,
        ).order_by(ApiWorkspaceCase.id)))
    else:
        rows = db.scalars(query.where(ApiWorkspaceCase.id.in_(details.case_ids)))
        owned = {row.id: row for row in rows}
        if len(owned) != len(details.case_ids):
            raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '所选用例中有记录不存在。')
        cases = [owned[case_id] for case_id in details.case_ids]

    if not cases:
        raise ApiError(422, 'API_TEST_BATCH_EMPTY', '批量任务至少需要一个已保存的用例。')
    return [plan_step(case_record(row), ScenarioStep(case_id=row.id)) for row in cases]


def variable_names(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield from VARIABLE.findall(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from variable_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from variable_names(item)


def credential_values(request: WorkspaceRequest) -> list[str]:
    values = [cookie.value for cookie in request.cookies]
    auth = request.auth
    if isinstance(auth, BearerAuth):
        token = auth.token.strip()
        values.append(token[7:].strip() if token.lower().startswith('bearer ') else token)
    elif isinstance(auth, BasicAuth):
        values.append(auth.password)
    elif isinstance(auth, ApiKeyAuth):
        values.append(auth.value)
    return values


def check_template_credentials(
    steps: list[tuple[PlannedStep, ExecutionTarget | None]],
    headers_map: dict[ScopeKey, list[PoolHeaderDefinition]] | None = None,
) -> None:
    for index, (step, target) in enumerate(steps, start=1):
        if not step.enabled or (target is not None and target.local_send):
            continue
        request = step.request
        values = credential_values(request)
        inherited = active_inherited_headers(
            headers_map or {}, step.location, request.disabled_inherited_headers, request.headers,
        )
        for field in (*request.query, *request.form_body, *request.headers, *inherited):
            if is_secret_key(field.name):
                value = field.value.strip()
                if field.name.lower() == 'authorization':
                    scheme, separator, credential = value.partition(' ')
                    if separator and scheme.lower() in {'bearer', 'basic'}:
                        value = credential.strip()
                values.append(value)
        for match in SECRET_TEXT.finditer(request.raw_body):
            values.append(match[0][len(match[1]):].strip('"\''))
        try:
            assert_no_literal_secrets(request.json_body)
            if any(VARIABLE.fullmatch(value) is None for value in values):
                raise ValueError('literal credential')
        except ValueError:
            raise ApiError(
                422, 'API_TEST_TEMPLATE_CREDENTIAL',
                f'第 {index} 步「{step.name}」包含明文凭证。请在已保存用例或公共请求头里改用敏感变量引用。',
            ) from None


def check_batch_variables(
    steps: list[tuple[PlannedStep, ExecutionTarget | None]],
    environment: EnvironmentContext,
    rows: list[dict[str, JsonScalar]],
    *, owner_id: int = 0, pools: dict[ScopeKey, list[PoolDefinition]] | None = None,
    headers_map: dict[ScopeKey, list[PoolHeaderDefinition]] | None = None,
) -> None:
    checks: list[StepCheck] = []
    for number, (step, target) in enumerate(steps, 1):
        if target is None or not step.enabled:
            continue
        request = step.request
        try:
            writes = script_variables(request.pre_script) if request.pre_script else set()
        except SandboxError as exc:
            raise ApiError(422, 'API_TEST_SANDBOX', f'第 {number} 步的前置脚本无效。{exc}') from None
        template = request.model_dump(include=VARIABLE_FIELDS)
        for key in ('query', 'headers', 'form_body'):
            template[key] = [row for row in template[key] if row['enabled']]
        inherited = active_inherited_headers(
            headers_map or {}, step.location, request.disabled_inherited_headers, request.headers,
        )
        names = set(variable_names(template))
        names.update(variable_names([item.value for item in inherited]))
        rules = {rule.name: rule for rule in (*request.extract, *step.extract)}
        outputs = {
            name: ScopedValue(
                'pending',
                secret=rule.secret or (not rule.visible and (
                    is_secret_key(name) or any(is_secret_key(part) for part in rule.field.split('.'))
                )),
                source='临时提取',
                target_id=target.id,
            )
            for name, rule in rules.items()
        }
        checks.append(StepCheck(
            number=number,
            step=step,
            target=target,
            names=names,
            path_names=set(VARIABLE.findall(request.path)),
            credential_names={
                match[1] for value in credential_values(request)
                if (match := VARIABLE.fullmatch(value.strip())) is not None
            },
            outputs=outputs,
            script_writes=writes,
        ))

    for row_number, data in enumerate(rows, start=1):
        try:
            merged = with_public_overrides(environment.variables, data, 'CSV 数据行')
            overrides = {name: merged[name] for name in data}
        except ApiError as exc:
            raise ApiError(exc.status, exc.code, f'数据第 {row_number} 行无法执行。{exc.message}') from None

        pending: set[str] = set()
        upstream: dict[str, ScopedValue] = {}
        for check in checks:
            label = f'数据第 {row_number} 行的第 {check.number} 步「{check.step.name}」'
            request = check.step.request
            values, dynamic = resolve_pool(
                owner_id, pools or {}, check.step.location, environment.variables, upstream, overrides,
                check.target.id, monotonic(), manual=check.target.local_send, preflight=True,
            )
            for name in check.script_writes - overrides.keys():
                values[name] = ScopedValue('pending', is_secret_key(name) or name in check.credential_names,
                                           '前置脚本', check.target.id)
            variables = RequestVariables(values, check.target, environment)
            try:
                for name in sorted(check.names):
                    if name not in values:
                        producer = next((
                            candidate.number for candidate in checks
                            if candidate.number >= check.number and name in candidate.outputs
                        ), None)
                        if producer is not None:
                            raise RequestPreparationError(f'变量 {name} 要到第 {producer} 步才提取。')
                    variables.read(
                        name, allow_secret=name not in check.path_names,
                        credential=name in check.credential_names,
                    )
            except RequestPreparationError as exc:
                raise ApiError(422, 'API_TEST_BATCH_VARIABLE', f'{label}无法执行。{exc}') from None

            # 响应提取值在执行时才能得到，实际路径由执行器再次校验。
            if not check.path_names.intersection((pending - overrides.keys()) | dynamic | (check.script_writes - overrides.keys())):
                try:
                    path = variables.text(request.path, allow_secret=False)
                    permitted = check.target.permits(request.method, path)
                except ValueError:
                    raise ApiError(422, 'API_TEST_BATCH_PATH', f'{label}替换变量后的路径格式无效。') from None
                if not permitted:
                    raise ApiError(422, 'API_TEST_BATCH_PATH', f'{label}的方法或路径超出目标授权范围。')

            if check.step.scenario_id is not None:
                private = {name: value for name, value in values.items() if value.source == '接口私有变量池'}
                upstream.update(private)
                pending.update(private.keys() & dynamic)
            upstream.update(check.outputs)
            pending.update(check.outputs)


def load_plan(db: Db, owner_id: int, details: BatchInput):
    steps = select_steps(db, owner_id, details)
    environment = environment_context(db, owner_id, details.environment_id)
    targets = allowed_workbench_targets(owner_id)
    allow_local = get_settings().api_test_local_send_enabled
    plan: list[tuple[PlannedStep, ExecutionTarget | None]] = []

    for index, step in enumerate(steps, start=1):
        if not step.enabled:
            plan.append((step, None))
            continue
        request = step.request
        may_match_origin = request.target_id == DRAFT_TARGET and any(
            target.origin == request.origin for target in targets.values()
        )
        if (
            environment.target_id is None and request.target_id == DRAFT_TARGET
            and request.origin is not None and not may_match_origin and allow_local
        ):
            try:
                target = resolve_local_send(request.origin)
            except TargetPolicyError as exc:
                raise ApiError(422, 'API_TEST_BATCH_TARGET', f'第 {index} 步「{step.name}」无法直接发送：{exc}') from None
            bound_request = request.model_copy(update={'target_id': DRAFT_TARGET, 'origin': target.origin})
            plan.append((step.model_copy(update={'request': bound_request}), target))
            continue

        if environment.target_id not in targets and request.target_id not in targets and not may_match_origin:
            raise ApiError(
                403, 'API_TEST_BATCH_TARGET',
                f'第 {index} 步「{step.name}」需要已授权的测试目标。请选择对应的执行环境。',
            )
        target = target_for_request(targets, request, environment.target_id)
        if not target.local_send and not any(grant.method == request.method for grant in target.grants):
            raise ApiError(
                422, 'API_TEST_BATCH_PATH',
                f'第 {index} 步「{step.name}」的请求方法超出目标授权范围。',
            )

        bound_request = request.model_copy(update={'target_id': target.id, 'origin': target.origin})
        plan.append((step.model_copy(update={'request': bound_request}), target))

    dataset = owned_record(db, ApiDataset, owner_id, details.dataset_id) if details.dataset_id is not None else None
    if not any(step.enabled for step, _ in plan):
        raise ApiError(422, 'API_TEST_FLOW_EMPTY', '请至少启用一个业务流程步骤。')
    if dataset is not None:
        dataset_usable(dataset, [step.location for step, _ in plan if step.enabled])
    rows = iteration_rows(dataset, details.repeat, details.read_mode)
    if not 1 <= len(plan) * len(rows) <= MAX_BATCH_REQUESTS:
        raise ApiError(422, 'API_TEST_BATCH_SIZE', '单个任务最多处理 200 个步骤，请减少接口、轮数或数据行。')
    return plan, environment, dataset, rows


def require_queue_room(db: Db, owner_id: int) -> None:
    waiting = db.scalar(select(func.count()).select_from(ApiBatchJob).where(
        ApiBatchJob.owner_id == owner_id, ApiBatchJob.status.in_(ACTIVE_JOB_STATUSES),
    )) or 0
    if waiting >= 3:
        raise ApiError(409, 'API_TEST_BATCH_QUEUE_LIMIT', '当前账号最多可同时保留三个待执行或运行中的任务。')


def enqueue_job(
    db: Db, owner_id: int, details: BatchInput, request_id: str, *, from_template: bool = False,
) -> dict:
    require_queue_room(db, owner_id)
    plan, environment, dataset, rows = load_plan(db, owner_id, details)
    active_locations = [step.location for step, _ in plan if step.enabled]
    headers_map = header_snapshot(db, owner_id, active_locations)
    if from_template or details.loop:
        check_template_credentials(plan, headers_map=headers_map)
    pools = pool_snapshot(db, owner_id, active_locations)
    check_batch_variables(plan, environment, rows, owner_id=owner_id, pools=pools, headers_map=headers_map)

    row = ApiBatchJob(
        owner_id=owner_id, name=details.name, environment_id=details.environment_id, environment_name=environment.name,
        dataset_name=dataset.name if dataset else None,
        plan=[step.model_dump(mode='json') for step, _ in plan],
        data_rows=rows, failure_policy=details.failure_policy,
        remaining_timeout_seconds=details.timeout_seconds, total=len(plan) * len(rows),
    )
    db.add(row)
    event = 'api_template_queued' if from_template else 'api_batch_queued'
    db.add(AuditLog(user_id=owner_id, event=event, request_id=request_id))
    db.commit()
    return job_view(row, {})


def template_view(row: ApiRegressionTemplate) -> dict:
    return {**row.config, 'id': row.id, 'name': row.name}


def save_template(
    db: Db, owner_id: int, details: BatchInput, request_id: str,
    row: ApiRegressionTemplate | None = None,
) -> dict:
    existing = select(ApiRegressionTemplate.id).where(
        ApiRegressionTemplate.owner_id == owner_id,
        ApiRegressionTemplate.name == details.name,
    )
    if row is not None:
        existing = existing.where(ApiRegressionTemplate.id != row.id)
    if db.scalar(existing) is not None:
        raise ApiError(409, 'API_TEST_TEMPLATE_NAME_EXISTS', '已有同名回归模板，请使用另一个名称。')

    load_plan(db, owner_id, details)
    if row is None:
        check_quota(db, ApiRegressionTemplate, owner_id, MAX_TEMPLATES)
        row = ApiRegressionTemplate(owner_id=owner_id)
        db.add(row)
    row.name = details.name
    row.config = details.model_dump(mode='json', exclude={'name'})
    db.add(AuditLog(user_id=owner_id, event='api_template_saved', request_id=request_id))
    db.commit()
    return template_view(row)


@router.get('')
def list_jobs(db: Db, session: CurrentSession, before: Annotated[int | None, Query(ge=1)] = None):
    query = select(ApiBatchJob).where(ApiBatchJob.owner_id == session.user_id)
    if before is not None:
        query = query.where(ApiBatchJob.id < before)
    rows = list(db.scalars(query.order_by(ApiBatchJob.id.desc()).limit(30)))
    counts = job_counts(db, [row.id for row in rows])
    return [job_view(row, counts.get(row.id, {})) for row in rows]


@router.post('', status_code=202, dependencies=[SAME_ORIGIN])
def create_job(details: BatchInput, request: Request, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return enqueue_job(db, owner_id, details, request.state.request_id)


@router.get('/templates')
def list_templates(db: Db, session: CurrentSession):
    rows = db.scalars(select(ApiRegressionTemplate).where(
        ApiRegressionTemplate.owner_id == session.user_id,
    ).order_by(ApiRegressionTemplate.id.desc()).limit(MAX_TEMPLATES))
    return [template_view(row) for row in rows]


@router.post('/templates', status_code=201, dependencies=[SAME_ORIGIN])
def create_template(details: BatchInput, request: Request, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    return save_template(db, owner_id, details, request.state.request_id)


@router.put('/templates/{template_id}', dependencies=[SAME_ORIGIN])
def update_template(template_id: StoredId, details: BatchInput, request: Request, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiRegressionTemplate, owner_id, template_id)
    return save_template(db, owner_id, details, request.state.request_id, row)


@router.delete('/templates/{template_id}', status_code=204, dependencies=[SAME_ORIGIN])
def delete_template(template_id: StoredId, request: Request, db: Db, session: WorkspaceChange) -> Response:
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiRegressionTemplate, owner_id, template_id)
    db.delete(row)
    db.add(AuditLog(user_id=owner_id, event='api_template_deleted', request_id=request.state.request_id))
    db.commit()
    return Response(status_code=204)


@router.post('/templates/{template_id}/run', status_code=202, dependencies=[SAME_ORIGIN])
def run_template(template_id: StoredId, request: Request, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    row = owned_record(db, ApiRegressionTemplate, owner_id, template_id)
    details = BatchInput.model_validate({**row.config, 'name': row.name})
    return enqueue_job(db, owner_id, details, request.state.request_id, from_template=True)


@router.get('/{job_id}')
def get_job(job_id: StoredId, db: Db, session: CurrentSession,
            offset: Annotated[int, Query(ge=0, le=MAX_BATCH_REQUESTS)] = 0, live: bool = False):
    row = owned_record(db, ApiBatchJob, session.user_id, job_id)
    return {
        'job': job_view(row, job_counts(db, [row.id]).get(row.id, {})),
        'steps': [result_view(result, session.user_id if live else None)
                  for result in results_for(db, row.id, offset, 30)],
    }


@router.post('/{job_id}/rows/{row_number}/rerun', status_code=202, dependencies=[SAME_ORIGIN])
def rerun_job_row(job_id: StoredId, row_number: StoredId, request: Request, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    previous = owned_record(db, ApiBatchJob, owner_id, job_id)
    if previous.status in ACTIVE_JOB_STATUSES:
        raise ApiError(409, 'API_TEST_JOB_ACTIVE', '请在原任务结束后重跑该轮。')
    if not 1 <= row_number <= len(previous.data_rows) or db.scalar(select(ApiBatchResult.job_id).where(
        ApiBatchResult.job_id == job_id, ApiBatchResult.row_number == row_number,
    ).limit(1)) is None:
        raise ApiError(404, 'API_TEST_BATCH_ROW_NOT_FOUND', '该轮还没有可重跑的结果。')
    require_queue_room(db, owner_id)
    environment_context(db, owner_id, previous.environment_id)
    rerun = ApiBatchJob(
        owner_id=owner_id, name=(previous.name[:64] + f' · 重跑第 {row_number} 轮')[:80],
        environment_id=previous.environment_id, environment_name=previous.environment_name,
        dataset_name=previous.dataset_name, plan=previous.plan, data_rows=[previous.data_rows[row_number - 1]],
        failure_policy=previous.failure_policy, total=len(previous.plan),
        remaining_timeout_seconds=previous.remaining_timeout_seconds,
    )
    db.add(rerun)
    db.add(AuditLog(user_id=owner_id, event='api_batch_row_rerun', request_id=request.state.request_id))
    db.commit()
    return job_view(rerun, {})


@router.get('/{job_id}/report')
def job_report(job_id: StoredId, db: Db, session: CurrentSession):
    row = owned_record(db, ApiBatchJob, session.user_id, job_id)
    return {
        'job': job_view(row, job_counts(db, [row.id]).get(row.id, {})),
        'steps': [result_view(result) for result in results_for(db, row.id)],
    }


@router.post('/{job_id}/cancel', dependencies=[SAME_ORIGIN])
def cancel_job(job_id: StoredId, request: Request, db: Db, session: WorkspaceChange):
    row = db.scalar(select(ApiBatchJob).where(
        ApiBatchJob.owner_id == session.user_id, ApiBatchJob.id == job_id,
    ).with_for_update())
    if row is None:
        raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '当前接口任务不存在。')

    if row.status == 'queued':
        row.status = 'cancelled'
        row.finished_at = utc_now()
        row.message = '任务已从队列取消。'
    elif row.status == 'running':
        row.cancel_requested = True
        row.message = '已请求停止。当前请求结束后取消后续步骤。'

    db.add(AuditLog(user_id=session.user_id, event='api_batch_cancel', request_id=request.state.request_id))
    db.commit()
    return job_view(row, job_counts(db, [row.id]).get(row.id, {}))
