from dataclasses import replace
from secrets import token_urlsafe

import pytest

from app import api_targets
from app.api import ApiError
from app.api_jobs import check_batch_variables, check_template_credentials
from app.api_lab_store import EnvironmentContext
from app.api_targets import DEMO_TARGET
from app.api_workspace import PlannedStep
from app.api_workspace_schemas import Extraction, WorkspaceRequest
from app.security import API_PREFIX
from test_routes import login_with, mysql_client


API_TESTS = API_PREFIX + '/api-tests'
JOBS = API_TESTS + '/jobs'


def create_plan() -> list[tuple[PlannedStep, api_targets.ExecutionTarget]]:
    create = PlannedStep(
        case_id=1,
        name='新增物料',
        request=WorkspaceRequest(
            target_id='local-demo', method='POST', path='/items',
            json_body={'name': '{{item_name}}'},
        ),
        extract=[Extraction(name='item_id', source='json', field='id')],
    )
    read = PlannedStep(
        case_id=2,
        name='查询物料',
        request=WorkspaceRequest(target_id='local-demo', method='GET', path='/items/{{item_id}}'),
    )
    return [(create, DEMO_TARGET), (read, DEMO_TARGET)]


def test_preflight_accepts_dataset_and_earlier_extraction():
    check_batch_variables(
        create_plan(),
        EnvironmentContext(None, None, {}),
        [{'item_name': 'fixture-one'}, {'item_name': 'fixture-two'}],
    )


def test_preflight_names_the_data_row_and_missing_variable():
    with pytest.raises(ApiError) as caught:
        check_batch_variables(
            create_plan(),
            EnvironmentContext(None, None, {}),
            [{'item_name': 'fixture-one'}, {}],
        )
    assert caught.value.code == 'API_TEST_BATCH_VARIABLE'
    assert '第 2 行' in caught.value.message
    assert '第 1 步' in caught.value.message
    assert 'item_name' in caught.value.message


def test_preflight_rejects_reference_to_later_step():
    with pytest.raises(ApiError) as caught:
        check_batch_variables(
            list(reversed(create_plan())),
            EnvironmentContext(None, None, {}),
            [{'item_name': 'fixture-one'}],
        )
    assert caught.value.code == 'API_TEST_BATCH_VARIABLE'
    assert '变量 item_id 要到第 2 步才提取' in caught.value.message


def test_template_rejects_literal_credentials_without_echoing_the_value():
    request = WorkspaceRequest(
        target_id='local-demo', method='POST', path='/items',
        json_body={'password': 'fixture-credential'},
    )
    with pytest.raises(ApiError) as caught:
        check_template_credentials([(PlannedStep(name='登录', request=request), DEMO_TARGET)])
    assert caught.value.code == 'API_TEST_TEMPLATE_CREDENTIAL'
    assert 'fixture-credential' not in caught.value.message


@pytest.mark.mysql
def test_template_save_edit_run_and_owner_boundary(mysql_client, monkeypatch):
    client, new_data = mysql_client
    settings = replace(
        api_targets.get_settings(),
        api_test_demo_enabled=True,
        api_test_demo_token=token_urlsafe(32),
    )
    monkeypatch.setattr(api_targets, 'get_settings', lambda: settings)

    assert client.get(JOBS + '/templates').status_code == 401
    owner = new_data('owner')
    assert client.post(API_PREFIX + '/auth/register', json=owner).status_code == 201
    login = login_with(client, owner)
    assert login.status_code == 200
    headers = {'X-CSRF-Token': login.json()['csrf_token']}

    case = client.post(API_TESTS + '/cases', headers=headers, json={
        'name': '新增物料',
        'request': {
            'target_id': 'local-demo', 'method': 'POST', 'path': '/items',
            'json_body': {'name': '{{item_name}}'},
        },
    })
    assert case.status_code == 201
    config = {'name': '物料回归', 'case_ids': [case.json()['id']]}

    assert client.post(JOBS + '/templates', json=config).status_code == 403
    saved = client.post(JOBS + '/templates', headers=headers, json=config)
    assert saved.status_code == 201
    template = saved.json()
    path = JOBS + '/templates/' + str(template['id'])
    duplicate = client.post(JOBS + '/templates', headers=headers, json=config)
    assert duplicate.status_code == 409

    rejected = client.post(path + '/run', headers=headers)
    assert rejected.status_code == 422
    assert rejected.json()['code'] == 'API_TEST_BATCH_VARIABLE'
    assert client.get(JOBS).json() == []

    dataset = client.post(API_TESTS + '/datasets', headers=headers, json={
        'name': '回归数据',
        'rows': [{'item_name': 'fixture-one'}, {'item_name': 'fixture-two'}],
    })
    assert dataset.status_code == 201
    updated = client.put(path, headers=headers, json={**config, 'dataset_id': dataset.json()['id']})
    assert updated.status_code == 200

    queued = client.post(path + '/run', headers=headers)
    assert queued.status_code == 202
    assert queued.json()['status'] == 'queued'
    assert queued.json()['total'] == 2
    assert client.get(JOBS + '/templates').json() == [updated.json()]

    other = new_data('other')
    assert client.post(API_PREFIX + '/auth/register', json=other).status_code == 201
    login = login_with(client, other)
    assert login.status_code == 200
    other_headers = {'X-CSRF-Token': login.json()['csrf_token']}
    assert client.get(JOBS + '/templates').json() == []
    assert client.post(path + '/run', headers=other_headers).status_code == 404
    assert client.put(path, headers=other_headers, json=config).status_code == 404
    assert client.delete(path, headers=other_headers).status_code == 404

    login = login_with(client, owner)
    assert login.status_code == 200
    owner_headers = {'X-CSRF-Token': login.json()['csrf_token']}
    assert client.delete(path, headers=owner_headers).status_code == 204
    assert client.get(JOBS + '/templates').json() == []
    assert client.get(JOBS + '/' + str(queued.json()['id'])).status_code == 200