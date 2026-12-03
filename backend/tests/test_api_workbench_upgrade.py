from datetime import timedelta
from time import monotonic
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app import api_ai_drafts, api_live_values
from app.api_lab_store import ScopedValue, Variable, save_variables
from app.api_sandbox import SandboxError, sandbox_call, script_variables
from app.api_scope import PoolDefinition, WorkbenchLocation, iteration_rows, resolve_pool
from app.api_workspace_schemas import LiveExtraction
from app.db import utc_now
from app.security import API_PREFIX
from test_routes import login_with, mysql_client


BASE = API_PREFIX + '/api-tests'


def test_scripts_publish_scalar_results_and_reject_system_libraries():
    script = 'import hashlib\nvars["number"] = int(vars.get("initial", 0)) + 1\nresult = hashlib.sha256(str(vars["number"])).hexdigest()'
    assert script_variables(script) == {'number'}
    result = sandbox_call('script', script=script, values={'initial': 6})
    assert result['writes'] == {'number': 7}
    assert len(result['result']) == 64
    with pytest.raises(SandboxError):
        sandbox_call('script', script='import os')
    with pytest.raises(SandboxError):
        sandbox_call('script', script='result = 1', timeout=0)
    assert sandbox_call('regex', pattern=r'id=(\d+)', body='id=472', group=1)['result'] == '472'


def test_pool_resolution_respects_scope_precedence_and_refreshes_dynamic_values(monkeypatch):
    monkeypatch.setenv('AI_CONFIG_ENCRYPTION_KEY', Fernet.generate_key().decode('ascii'))
    def fixed(scope, value):
        stored = save_variables([Variable(name='marker', value=value)], [], 11)
        return PoolDefinition('marker', scope, 'fixed', stored, {}, False)

    pools = {
        ('global', 0): [fixed('global', 'all')],
        ('project', 15): [fixed('project', 'project')],
        ('module', 16): [fixed('module', 'module'),
                         PoolDefinition('nonce', 'module', 'random', None, {'rule': {'kind': 'uuid'}}, False)],
        ('api', 17): [fixed('api', 'api'),
                      PoolDefinition('suffix', 'api', 'python', None, {'script': 'result = vars["marker"] + "-run"'}, False)],
        ('module', 20): [fixed('module', 'another')],
    }
    env = {'marker': ScopedValue('base')}

    def values(location, upstream=None, overrides=None):
        return resolve_pool(11, pools, location, env, upstream or {}, overrides or {}, 'approved', monotonic() + 5)[0]

    assert values(WorkbenchLocation())['marker'].value == 'all'
    assert values(WorkbenchLocation(15))['marker'].value == 'project'
    assert values(WorkbenchLocation(15, 16))['marker'].value == 'module'
    location = WorkbenchLocation(15, 16, 17)
    first = values(location)
    assert first['marker'].value == 'api'
    assert first['suffix'].value == 'api-run'
    assert values(location)['nonce'].value != first['nonce'].value
    assert values(WorkbenchLocation(15, 20))['marker'].value == 'another'
    assert 'suffix' not in values(WorkbenchLocation(15, 20))
    assert values(location, {'marker': ScopedValue('extracted')})['suffix'].value == 'extracted-run'
    assert values(location, {'marker': ScopedValue('extracted')}, {'marker': ScopedValue('row')})['suffix'].value == 'row-run'


def test_csv_read_modes_keep_row_boundaries():
    dataset = SimpleNamespace(rows=[{'row': 1}, {'row': 2}], read_mode='sequential')
    assert iteration_rows(dataset, 1, None) == dataset.rows
    assert iteration_rows(dataset, 1, 'stop') == [{'row': 1}]
    assert iteration_rows(dataset, 5, 'stop') == dataset.rows
    assert iteration_rows(dataset, 3, 'cycle') == [{'row': 1}, {'row': 2}, {'row': 1}]
    sampled = iteration_rows(dataset, 5, 'random')
    assert len(sampled) == 5 and all(row in dataset.rows for row in sampled)


def test_live_extractions_require_owner_and_expire(monkeypatch):
    cipher = Fernet(Fernet.generate_key())
    monkeypatch.setattr(api_live_values, 'cipher', lambda: cipher)
    item = LiveExtraction(name='token', value='fake-test-token', case_id=9, scenario_id=2, collection_id=1,
                          folder_id=6, origin='http://127.0.0.1:8001', step=1, source='json', field='token', secret=True)
    stored = api_live_values.store_live_values(12, [item])
    assert stored and b'fake-test-token' not in stored
    assert api_live_values.read_live_values(12, stored, utc_now()) == [item]
    assert api_live_values.read_live_values(13, stored, utc_now()) == []
    assert api_live_values.read_live_values(12, stored, utc_now() - timedelta(minutes=31)) == []


def sign_in(client, data):
    assert client.post(API_PREFIX + '/auth/register', json=data).status_code == 201
    response = login_with(client, data)
    assert response.status_code == 200
    return {'X-CSRF-Token': response.json()['csrf_token']}


@pytest.mark.mysql
def test_tree_move_copies_flow_and_blocks_cross_owner_access(mysql_client, monkeypatch):
    monkeypatch.setenv('AI_CONFIG_ENCRYPTION_KEY', Fernet.generate_key().decode('ascii'))
    client, new_data = mysql_client
    assert client.get(BASE + '/pools').status_code == 401
    headers = sign_in(client, new_data('project-owner'))

    def create(path, payload):
        response = client.post(BASE + path, headers=headers, json=payload)
        assert response.status_code == 201, response.json()
        return response.json()

    first = create('/collections', {'name': '源项目'})['id']
    second = create('/collections', {'name': '目标项目'})['id']
    source = create('/folders', {'name': '源模块', 'collection_id': first})['id']
    dest = create('/folders', {'name': '目标模块', 'collection_id': second})['id']
    module_scope = {'scope_type': 'module', 'scope_id': source}
    create('/pools/categories', {**module_scope, 'name': '数据'})
    create('/pools', {**module_scope, 'name': 'fixture_id', 'value': 1, 'category': '数据'})
    flow = create('/scenarios', {'name': '目标流程', 'collection_id': second, 'folder_id': dest})
    request = {'target_id': 'local-demo', 'method': 'GET', 'path': '/items/{{fixture_id}}',
               'query': [{'name': 'keep', 'value': 'yes', 'enabled': False}], 'pre_script': 'vars["sample"] = 10'}
    original = create('/cases', {'name': '请求', 'collection_id': first, 'folder_id': source, 'request': request})
    settings = client.get(BASE + '/pools', params={'scope_type': 'api', 'scope_id': original['id']})
    assert settings.status_code == 200
    assert settings.json()['effective'][0]['name'] == 'fixture_id'
    assert client.get(BASE + '/pools', params={'scope_type': 'module'}).status_code == 422

    action = {'kind': 'case', 'id': original['id'],
              'destination': {'project_id': second, 'module_id': dest, 'flow_id': flow['id']}}
    warning = client.post(BASE + '/tree/move', headers=headers, json=action)
    assert warning.status_code == 200
    assert warning.json()['requires_confirmation'] and warning.json()['missing_variables'] == ['fixture_id']
    saved = client.post(BASE + '/tree/move', headers=headers, json={**action, 'confirm_missing': True}).json()['node']
    assert (saved['id'], saved['collection_id'], saved['folder_id'], saved['flow_id']) == (original['id'], second, dest, flow['id'])
    assert saved['request'] == original['request']
    create('/pools', {'scope_type': 'api', 'scope_id': saved['id'], 'name': 'fixture_id', 'value': 2})
    actual = client.get(BASE + '/pools', params={'scope_type': 'api', 'scope_id': saved['id']}).json()['effective']
    assert [(item['scope_type'], item['value']) for item in actual] == [('api', 2)]

    copy = client.post(BASE + '/tree/copy', headers=headers, json={
        'kind': 'flow', 'id': flow['id'], 'destination': {'project_id': first, 'module_id': source},
    })
    assert copy.status_code == 200, copy.json()
    clone = copy.json()['node']
    clone_id = clone['steps'][0]['case_id']
    assert clone['id'] != flow['id'] and clone_id != saved['id']
    cloned_case = next(item for item in client.get(BASE + '/workspace').json()['cases'] if item['id'] == clone_id)
    assert cloned_case['request'] == saved['request']
    inherited = client.get(BASE + '/pools', params={'scope_type': 'api', 'scope_id': clone_id}).json()['effective']
    assert [(item['scope_type'], item['value'], item['overrides']) for item in inherited] == [('api', 2, '模块')]

    other_headers = sign_in(client, new_data('other'))
    assert client.post(BASE + '/tree/move', headers=other_headers, json=action).status_code == 404
    assert client.get(BASE + '/pools', params=module_scope).status_code == 404
    assert client.get(BASE + '/workspace').json()['cases'] == []


@pytest.mark.mysql
@pytest.mark.parametrize('mode', ['document', 'requirement'])
def test_two_step_ai_drafts_apply_nested_changes_and_discard_noop(mysql_client, monkeypatch, mode):
    client, new_data = mysql_client
    headers = sign_in(client, new_data())
    target = {'target_id': 'unconfigured', 'method': 'POST', 'path': '/items',
              'body_mode': 'raw', 'raw_body': '{"deviceInfo":{"deviceId":"baseline"}}', 'raw_content_type': 'application/json'}
    points = [
        {'title': '缺字段', 'category': 'required', 'source_index': 0},
        {'title': '空报文', 'category': 'malformed', 'source_index': 0},
        {'title': '没有变化', 'category': 'type', 'source_index': 0},
    ]

    def model(_db, owner_id, model_id, _request_id, event, _prompt, data, timeout):
        assert owner_id > 0 and model_id == 1
        assert timeout == (300 if mode == 'document' else 240)
        if event == 'api_ai_points_requested':
            assert data['mode'] == mode
            return {'sources': [target], 'points': points}, 'model-fixture'
        assert event == 'api_ai_cases_requested'
        assert len(data['points']) == 3
        return {'cases': [
            {'name': '删除设备号', 'point_index': 0, 'changes': [{'location': 'body', 'field': 'deviceInfo.deviceId', 'action': 'omit'}]},
            {'name': '请求体为空', 'point_index': 1, 'raw_body': ''},
            {'name': '重复设置原值', 'point_index': 2, 'changes': [{'location': 'body', 'field': 'deviceInfo.deviceId',
                                                                    'action': 'set', 'value': 'baseline'}]},
        ]}, 'model-fixture'

    monkeypatch.setattr(api_ai_drafts, 'structured_model_call', model)
    inputs = {'text': 'POST /items，提交设备编号'} if mode == 'document' else {'request': target, 'requirements': '设备编号必填'}
    analyzed = client.post(BASE + '/ai-test-points', headers=headers, json={
        'mode': mode, 'model_config_id': 1, 'share_metadata': True, **inputs,
    })
    assert analyzed.status_code == 200, analyzed.json()
    assert len(analyzed.json()['points']) == 3
    generated = client.post(BASE + '/ai-test-cases', headers=headers, json={
        'mode': mode, 'model_config_id': 1, 'share_metadata': True, **analyzed.json(),
    })
    assert generated.status_code == 200, generated.json()
    first, second = generated.json()['drafts']
    assert first['request']['json_body'] == {'deviceInfo': {}}
    assert first['changes'][0]['field'] == 'deviceInfo.deviceId'
    assert second['request']['body_mode'] == 'raw' and second['request']['raw_body'] == ''
    adopted = client.post(BASE + '/cases/adopt', headers=headers, json={
        'cases': [{'name': item['name'], 'request': item['request']} for item in (first, second)],
    })
    assert adopted.status_code == 201 and len(adopted.json()) == 2
