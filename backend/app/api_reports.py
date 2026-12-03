from datetime import timezone
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import Field, model_validator
from sqlalchemy import select

from .api import ApiError, CurrentSession, Db, SAME_ORIGIN
from .api_lab_models import ApiBatchJob, ApiBatchResult, ApiBugDraft, ApiCollection
from .api_lab_store import lock_workspace, owned_record
from .api_testing import TestRunResult
from .api_workspace import StoredId, WorkspaceChange, WorkspaceRoute
from .api_workspace_models import ApiWorkspaceCase, ApiWorkspaceRun
from .api_workspace_schemas import WorkspaceId
from .schemas import InputSchema
from .security import API_PREFIX


router = APIRouter(prefix=f'{API_PREFIX}/api-tests', tags=['api-tests'], route_class=WorkspaceRoute)


class BugDraftInput(InputSchema):
    kind: Literal['run', 'job']
    source_id: WorkspaceId
    step_number: int = Field(strict=True, ge=1, le=100)
    row_number: int | None = Field(default=None, strict=True, ge=1, le=100)
    title: str | None = Field(default=None, max_length=120)
    severity: Literal['fatal', 'major', 'normal'] | None = None
    assignee: str = Field(default='', max_length=80)

    @model_validator(mode='after')
    def validate_scope(self):
        if (self.kind == 'job') != (self.row_number is not None):
            raise ValueError('a batch result requires a row number')
        return self


class ExportInput(InputSchema):
    case_id: WorkspaceId | None = None
    collection_id: WorkspaceId | None = None

    @model_validator(mode='after')
    def validate_scope(self):
        if (self.case_id is None) == (self.collection_id is None):
            raise ValueError('choose a case or collection')
        return self


def draft_view(row: ApiBugDraft) -> dict:
    evidence = dict(row.evidence)
    metadata = evidence.pop('draft_metadata', {})
    return {
        'id': row.id, 'title': row.title, 'source': row.source, 'status': 'draft',
        'created_at': row.created_at.replace(tzinfo=timezone.utc), 'result': evidence,
        'severity': metadata.get('severity'), 'assignee': metadata.get('assignee', ''),
    }


def source_result(db: Db, owner_id: int, details: BugDraftInput) -> tuple[str, str, TestRunResult]:
    if details.kind == 'run':
        run = owned_record(db, ApiWorkspaceRun, owner_id, details.source_id)
        if details.step_number > len(run.steps):
            raise ApiError(404, 'API_TEST_EVIDENCE_NOT_FOUND', '执行步骤不存在。')
        step = run.steps[details.step_number - 1]
        return f'run:{run.id}:{details.step_number}', step['name'], TestRunResult.model_validate(step['result'])
    job = owned_record(db, ApiBatchJob, owner_id, details.source_id)
    result = db.get(ApiBatchResult, (job.id, details.row_number, details.step_number))
    if result is None:
        raise ApiError(404, 'API_TEST_EVIDENCE_NOT_FOUND', '执行步骤不存在。')
    return f'job:{job.id}:{details.row_number}:{details.step_number}', result.name, TestRunResult.model_validate(result.evidence)


@router.get('/bug-drafts')
def bug_drafts(db: Db, session: CurrentSession):
    items = db.scalars(select(ApiBugDraft).where(ApiBugDraft.owner_id == session.user_id)
                       .order_by(ApiBugDraft.id.desc()).limit(50))
    return [draft_view(item) for item in items]


@router.post('/bug-drafts', status_code=201, dependencies=[SAME_ORIGIN])
def add_bug_draft(details: BugDraftInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    lock_workspace(db, owner_id)
    source, name, evidence = source_result(db, owner_id, details)
    if evidence.status != 'failed' or evidence.status_code is None:
        raise ApiError(409, 'API_TEST_EVIDENCE_NOT_FAILURE', '收到真实响应且判为失败的记录可生成 Bug 草稿。')
    row = db.scalar(select(ApiBugDraft).where(ApiBugDraft.owner_id == owner_id, ApiBugDraft.source == source))
    if row is None:
        title = (details.title or '').strip() or f'接口执行失败 · {name}'
        payload = evidence.model_dump(mode='json')
        payload['draft_metadata'] = {'severity': details.severity, 'assignee': details.assignee.strip()}
        row = ApiBugDraft(owner_id=owner_id, source=source, title=title[:120], evidence=payload)
        db.add(row)
        db.commit()
    return draft_view(row)


@router.delete('/bug-drafts/{draft_id}', status_code=204, dependencies=[SAME_ORIGIN])
def delete_bug_draft(draft_id: StoredId, db: Db, session: WorkspaceChange) -> Response:
    db.delete(owned_record(db, ApiBugDraft, session.user_id, draft_id))
    db.commit()
    return Response(status_code=204)


@router.post('/exports/pytest', dependencies=[SAME_ORIGIN])
def export_pytest(details: ExportInput, db: Db, session: WorkspaceChange):
    owner_id = session.user_id
    if details.case_id is not None:
        rows = [owned_record(db, ApiWorkspaceCase, owner_id, details.case_id)]
    else:
        owned_record(db, ApiCollection, owner_id, details.collection_id)
        rows = list(db.scalars(select(ApiWorkspaceCase).where(
            ApiWorkspaceCase.owner_id == owner_id, ApiWorkspaceCase.collection_id == details.collection_id,
        ).order_by(ApiWorkspaceCase.id)))
    if not rows:
        raise ApiError(422, 'API_TEST_EXPORT_EMPTY', '选中的项目没有接口。')
    selections = [(row.id, row.name) for row in rows]
    source = f"""# -*- coding: utf-8 -*-
# Install requests and pytest in an isolated Python environment.
# Set TF_API_USERNAME and TF_API_PASSWORD locally. Optional TF_API_ENVIRONMENT_ID
# chooses one of the current user's registered test environments.
# This script invokes the local TestFusion runner and its target authorization.
import os

import pytest
import requests

API = "http://127.0.0.1:8000/api/v1"
ORIGIN = "http://127.0.0.1:5173"
CASES = {selections!r}


@pytest.fixture(scope="module")
def platform():
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(
            API + "/auth/login",
            json={{"identifier": os.environ["TF_API_USERNAME"], "password": os.environ["TF_API_PASSWORD"]}},
            headers={{"Origin": ORIGIN}},
            timeout=10,
            allow_redirects=False,
        )
        assert response.status_code == 200, "Platform login failed"
        headers = {{"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}}
        yield client, headers


@pytest.mark.parametrize("case_id,name", CASES, ids=[name for _, name in CASES])
def test_saved_api_case(platform, case_id, name):
    client, headers = platform
    environment = os.getenv("TF_API_ENVIRONMENT_ID")
    payload = {{"environment_id": int(environment)}} if environment else {{}}
    response = client.post(
        f"{{API}}/api-tests/cases/{{case_id}}/run",
        headers=headers, json=payload, timeout=70, allow_redirects=False,
    )
    assert response.status_code == 200, f"Platform rejected {{name}} (HTTP {{response.status_code}})"
    run = response.json()
    assert run["status"] in {{"passed", "completed"}}, f"{{name}} failed; see TestFusion run #{{run['id']}}"
"""
    return {'filename': 'test_testfusion_api.py', 'source': source}
