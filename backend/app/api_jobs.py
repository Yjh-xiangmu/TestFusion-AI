from datetime import timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from pydantic import Field, model_validator
from sqlalchemy import func, select

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_lab_models import ApiBatchJob, ApiBatchResult, ApiCollection, ApiDataset
from .api_lab_store import (
    allowed_workbench_targets, environment_context, lock_workspace, owned_record, target_for_request, with_public_overrides,
)
from .api_workspace import (
    StoredId, WorkspaceChange, WorkspaceRoute, case_record, plan_scenario, plan_step, scenario_record,
)
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceScenario
from .api_workspace_schemas import ScenarioStep, WorkspaceId, WorkspaceName
from .db import utc_now
from .models import AuditLog
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests/jobs', tags=['api-tests'], route_class=WorkspaceRoute)
ACTIVE_JOB_STATUSES = {'queued', 'running'}
MAX_BATCH_REQUESTS = 200


class BatchInput(InputSchema):
    name: WorkspaceName
    case_ids: list[WorkspaceId] = Field(default_factory=list, max_length=30)
    collection_id: WorkspaceId | None = None
    scenario_id: WorkspaceId | None = None
    dataset_id: WorkspaceId | None = None
    environment_id: WorkspaceId | None = None
    failure_policy: Literal['stop', 'continue'] = 'stop'
    timeout_seconds: int = Field(default=90, strict=True, ge=1, le=600)

    @model_validator(mode='after')
    def validate_source(self):
        if sum([bool(self.case_ids), self.collection_id is not None, self.scenario_id is not None]) != 1:
            raise ValueError('select exactly one collection, scenario, or list of cases')
        if len(self.case_ids) != len(set(self.case_ids)):
            raise ValueError('duplicate case IDs')
        return self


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


def result_view(row: ApiBatchResult) -> dict:
    return {
        'row_number': row.row_number, 'step_number': row.step_number, 'case_id': row.case_id, 'name': row.name,
        'created_at': timestamp(row.created_at), 'result': row.evidence,
    }


def results_for(db: Db, job_id: int, offset: int = 0, limit: int = MAX_BATCH_REQUESTS):
    return list(db.scalars(select(ApiBatchResult).where(ApiBatchResult.job_id == job_id).order_by(
        ApiBatchResult.row_number, ApiBatchResult.step_number,
    ).offset(offset).limit(limit)))


def select_steps(db: Db, owner_id: int, details: BatchInput):
    if details.scenario_id is not None:
        scenario = scenario_record(owned_record(db, ApiWorkspaceScenario, owner_id, details.scenario_id))
        return plan_scenario(db, owner_id, scenario)
    query = select(ApiWorkspaceCase).where(ApiWorkspaceCase.owner_id == owner_id)
    if details.collection_id is not None:
        owned_record(db, ApiCollection, owner_id, details.collection_id)
        cases = list(db.scalars(query.where(ApiWorkspaceCase.collection_id == details.collection_id).order_by(ApiWorkspaceCase.id)))
    else:
        rows = db.scalars(query.where(ApiWorkspaceCase.id.in_(details.case_ids)))
        owned = {row.id: row for row in rows}
        if len(owned) != len(details.case_ids):
            raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '所选用例中有记录不存在。')
        cases = [owned[case_id] for case_id in details.case_ids]
    if not cases:
        raise ApiError(422, 'API_TEST_BATCH_EMPTY', '批量任务至少需要一个已保存的用例。')
    return [plan_step(case_record(row), ScenarioStep(case_id=row.id)) for row in cases]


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
    waiting = db.scalar(select(func.count()).select_from(ApiBatchJob).where(
        ApiBatchJob.owner_id == owner_id, ApiBatchJob.status.in_(ACTIVE_JOB_STATUSES),
    )) or 0
    if waiting >= 3:
        raise ApiError(409, 'API_TEST_BATCH_QUEUE_LIMIT', '当前账号最多可同时保留三个待执行或运行中的任务。')
    steps = select_steps(db, owner_id, details)
    environment = environment_context(db, owner_id, details.environment_id)
    targets = allowed_workbench_targets(owner_id)
    for step in steps:
        target_for_request(targets, step.request, environment.target_id)
    dataset = owned_record(db, ApiDataset, owner_id, details.dataset_id) if details.dataset_id is not None else None
    rows = dataset.rows if dataset else [{}]
    if rows:
        with_public_overrides(environment.variables, rows[0], '数据集')
    count = len(steps) * len(rows)
    if not 1 <= count <= MAX_BATCH_REQUESTS:
        raise ApiError(422, 'API_TEST_BATCH_SIZE', '单个任务最多可发送 200 次请求，请缩小集合或数据集。')
    row = ApiBatchJob(
        owner_id=owner_id, name=details.name, environment_id=details.environment_id, environment_name=environment.name,
        dataset_name=dataset.name if dataset else None, plan=[step.model_dump(mode='json') for step in steps],
        data_rows=rows, failure_policy=details.failure_policy, remaining_timeout_seconds=details.timeout_seconds, total=count,
    )
    db.add(row)
    db.add(AuditLog(user_id=owner_id, event='api_batch_queued', request_id=request.state.request_id))
    db.commit()
    return job_view(row, {})


@router.get('/{job_id}')
def get_job(job_id: StoredId, db: Db, session: CurrentSession, offset: Annotated[int, Query(ge=0, le=MAX_BATCH_REQUESTS)] = 0):
    row = owned_record(db, ApiBatchJob, session.user_id, job_id)
    return {
        'job': job_view(row, job_counts(db, [row.id]).get(row.id, {})),
        'steps': [result_view(result) for result in results_for(db, row.id, offset, 30)],
    }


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
        ApiBatchJob.id == job_id, ApiBatchJob.owner_id == session.user_id,
    ).with_for_update())
    if row is None:
        raise ApiError(404, 'API_TEST_WORKSPACE_NOT_FOUND', '任务不存在。')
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
