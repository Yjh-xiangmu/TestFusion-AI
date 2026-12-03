from datetime import timedelta
import logging
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .api import ApiError
from .api_execution import ExecutionScope, execute_request
from .api_headers import header_snapshot
from .api_lab_models import ApiBatchJob, ApiBatchResult
from .api_lab_store import ScopedValue, environment_context, with_public_overrides
from .api_live_values import store_live_values
from .api_scope import pool_snapshot
from .api_testing import TestRunResult
from .api_workspace import OUTCOME_RANK, PlannedStep, update_case_outcome, visible_extractions
from .api_workspace_schemas import DRAFT_TARGET
from .config import get_settings
from .db import get_engine, utc_now
from .models import User


logger = logging.getLogger('testfusion.api_worker')


def claim_job() -> ApiBatchJob | None:
    now = utc_now()
    with Session(get_engine(), expire_on_commit=False) as db:
        # An interrupted request may have changed the target. Never replay it automatically.
        db.execute(update(ApiBatchJob).where(
            ApiBatchJob.status == 'running', ApiBatchJob.lease_until <= now,
        ).values(status='error', finished_at=now, lease_token=None, lease_until=None,
                 message='执行进程中断，保留已记录的步骤。请核对目标状态后重新运行。'))
        row = db.scalar(select(ApiBatchJob).where(ApiBatchJob.status == 'queued').order_by(ApiBatchJob.id)
                        .limit(1).with_for_update(skip_locked=True))
        if row is not None:
            row.status, row.started_at = 'running', now
            row.lease_token = uuid4().hex
            row.lease_until = now + timedelta(seconds=row.remaining_timeout_seconds + 30)
        db.commit()
        return row


def active_job(db: Session, job: ApiBatchJob, *, lock: bool = False) -> ApiBatchJob | None:
    query = select(ApiBatchJob).where(
        ApiBatchJob.id == job.id, ApiBatchJob.lease_token == job.lease_token, ApiBatchJob.status == 'running',
    )
    return db.scalar(query.with_for_update() if lock else query)


def stop_reason(job: ApiBatchJob, deadline: float) -> tuple[str, str] | None:
    with Session(get_engine()) as db:
        row = active_job(db, job)
        if row is None or row.cancel_requested:
            return 'cancelled', '已取消，后续步骤未发送。'
        owner = db.scalar(select(User.status).where(User.id == job.owner_id))
        if owner != 'active':
            return 'error', '运行账号已失效，后续步骤未发送。'
        if job.environment_id is not None:
            # Recheck membership and current target availability between actual requests.
            environment_context(db, job.owner_id, job.environment_id)
    if monotonic() >= deadline:
        return 'timed_out', '任务已达到总时限，后续步骤未发送。'
    return None


def finish_job(job: ApiBatchJob, status: str, message: str | None = None) -> None:
    with Session(get_engine()) as db:
        row = active_job(db, job, lock=True)
        if row is not None:
            if row.cancel_requested:
                status, message = 'cancelled', '已取消，保留已执行的步骤。'
            row.status, row.finished_at, row.message = status, utc_now(), message
            row.lease_token = row.lease_until = None
            db.commit()


def record_step(
    job: ApiBatchJob, row_number: int, step_number: int, step: PlannedStep, result: TestRunResult,
    extracted: dict[str, ScopedValue],
) -> bool:
    live = visible_extractions(step, extracted, step_number, step.scenario_id)
    with Session(get_engine()) as db:
        if active_job(db, job, lock=True) is None:
            return False
        now = utc_now()
        db.add(ApiBatchResult(
            job_id=job.id, row_number=row_number, step_number=step_number, case_id=step.case_id,
            name=step.name, status=result.status, created_at=now, evidence=result.model_dump(mode='json'),
            live_values=store_live_values(job.owner_id, live),
        ))
        update_case_outcome(db, job.owner_id, step.case_id, result, now)
        db.commit()
        return True


def run_job(job: ApiBatchJob) -> None:
    deadline = monotonic() + job.remaining_timeout_seconds
    steps = [PlannedStep.model_validate(step) for step in job.plan]
    allow_local = get_settings().api_test_local_send_enabled
    with Session(get_engine()) as db:
        environment = environment_context(db, job.owner_id, job.environment_id)
        active_locations = [step.location for step in steps if step.enabled]
        pools = pool_snapshot(db, job.owner_id, active_locations)
        headers_map = header_snapshot(db, job.owner_id, active_locations)
    outcome = 'completed'
    for row_number, data_row in enumerate(job.data_rows, start=1):
        merged = with_public_overrides(environment.variables, data_row, 'CSV 数据行')
        overrides = {name: merged[name] for name in data_row}
        upstream: dict[str, ScopedValue] = {}
        for step_number, step in enumerate(steps, start=1):
            stop = stop_reason(job, deadline)
            if stop:
                finish_job(job, *stop)
                return
            if step.enabled:
                waited = 0
                if step.wait_ms:
                    begin = monotonic()
                    sleep(min(max(0, deadline - begin), step.wait_ms / 1000))
                    waited = round((monotonic() - begin) * 1000)
                    stop = stop_reason(job, deadline)
                    if stop:
                        finish_job(job, *stop)
                        return
                use_local = (
                    environment.target_id is None and step.request.target_id == DRAFT_TARGET
                    and bool(step.request.origin) and allow_local
                )
                result, extracted = execute_request(
                    step.request, job.owner_id, environment, environment.variables, extractions=tuple(step.extract),
                    remaining_seconds=deadline - monotonic(), local_send=use_local,
                    scope=ExecutionScope(
                        pools, step.location, upstream, overrides, step.scenario_id is not None, headers=headers_map,
                    ),
                )
                result.wait_ms = waited
            else:
                result, extracted = TestRunResult(status='completed', duration_ms=0, skipped=True), {}
            if not record_step(job, row_number, step_number, step, result, extracted):
                return
            upstream.update(extracted)
            if OUTCOME_RANK[result.status] > OUTCOME_RANK[outcome]:
                outcome = result.status
            if monotonic() >= deadline:
                finish_job(job, 'timed_out', '任务已达到总时限。')
                return
            if result.status in {'failed', 'error'} and job.failure_policy == 'stop':
                finish_job(job, outcome, '已按失败停止策略结束任务。')
                return
    finish_job(job, outcome)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logger.info('API test worker started')
    idle = Event()
    ready = False
    while True:
        try:
            job = claim_job()
            if not ready:
                logger.info('API test worker ready')
                ready = True
            if job is None:
                idle.wait(1)
                continue
            try:
                run_job(job)
            except ApiError as exc:
                finish_job(job, 'error', exc.message)
            except (ValidationError, ValueError, SQLAlchemyError) as exc:
                logger.warning('API worker job %s interrupted: %s', job.id, type(exc).__name__)
                finish_job(job, 'error', '任务未能继续。请核对已记录步骤和测试目标状态。')
        except SQLAlchemyError as exc:
            logger.warning('Worker database unavailable: %s', type(exc).__name__)
            idle.wait(3)


if __name__ == '__main__':
    main()