from dataclasses import replace
from json import dumps
from secrets import token_urlsafe
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app import api_execution, api_targets, api_workspace
from app.api import ApiError, require_session
from app.api_ai_drafts import AnalyzeInput, ProposedCase, describe_interface, make_proposal
from app.api_import import parse_import
from app.api_jobs import BatchInput
from app.api_lab_store import EnvironmentContext, ScopedValue, target_for_request, with_public_overrides
from app.api_targets import TargetPolicyError, parse_target_grants
from app.api_workspace import plan_step
from app.api_workspace_schemas import CaseRecord, ImportInput, ScenarioInput, ScenarioStep, WorkspaceRequest
from app.db import get_db
from app.main import app
from app.security import COOKIE_NAME, csrf_token


ORIGIN = 'http://127.0.0.1:5173'
BASE = '/api/v1/api-tests'
TARGET = {
    'id': 'local-check', 'name': 'Local test service', 'origin': 'http://127.0.0.1:8100',
    'address': '127.0.0.1', 'user_ids': [8], 'routes': [{'method': 'GET', 'path': '/items/{item_id}'}],
}


def test_request_timeout_defaults_and_custom_limit():
    request = {'target_id': 'unconfigured', 'method': 'GET', 'path': '/items/1'}
    assert WorkspaceRequest.model_validate(request).timeout_ms == 30_000
    debug = api_workspace.DebugInput(request={**request, 'timeout_ms': 120_000})
    assert debug.request.timeout_ms == debug.timeout_ms == 120_000
    assert WorkspaceRequest.model_validate({**request, 'timeout_ms': 5000}).timeout_ms == 5000
    with pytest.raises(ValidationError):
        WorkspaceRequest.model_validate({**request, 'timeout_ms': 120_001})
    assert BatchInput(name='慢接口回归', case_ids=[1]).timeout_seconds == 300


def test_chrome_clipboard_populates_fields_and_discards_credentials():
    imported = parse_import(ImportInput(format='browser', text="""请求网址
http://127.0.0.1:8100/items?limit=2&token=example-token
请求方法
GET
状态代码
200 OK
响应标头
x-old: omit
请求标头
accept: application/json
authorization: Bearer example-credential
cookie: session=example-cookie
""")).drafts[0]
    assert imported.request.target_id == 'unconfigured'
    assert imported.request.origin == 'http://127.0.0.1:8100'
    assert [(part.name, part.value) for part in imported.request.query] == [('limit', '2')]
    assert [(part.name, part.value) for part in imported.request.headers] == [('accept', 'application/json')]
    assert imported.request.auth.token == '{{access_token}}'
    assert imported.analysis.status_codes == [200]
    assert 'example-' not in imported.model_dump_json()


def test_copied_url_does_not_require_parameters():
    draft = parse_import(ImportInput(format='browser', text='Request URL https://github.com/Yjh-xiangmu/TestFusion-AI')).drafts[0]
    assert draft.request.origin == 'https://github.com'
    assert draft.request.path == '/Yjh-xiangmu/TestFusion-AI'
    assert draft.request.query == []
    assert draft.request.method == 'GET'


def test_clipboard_import_reads_markdown_network_details_and_payload_together():
    url = 'http://127.0.0.1:8100/api/v1/auth/login/'
    draft = parse_import(ImportInput(format='browser', text=f'''[{url}]({url})

**请求 URL**
[{url}]({url})
**Request method**
POST
**Status code**
200 OK
**Remote address**
127.0.0.1:7890
**Referrer policy**
strict-origin-when-cross-origin

1. \\
   {{username: "fixture-only", password: "fixture-only", remember: true}}
   1. password: "fixture-only"
   2. username: "fixture-only"
''')).drafts[0]
    assert draft.request.origin == 'http://127.0.0.1:8100'
    assert draft.request.path == '/api/v1/auth/login/'
    assert draft.request.method == 'POST'
    assert draft.request.assertions[0].expected == 200
    assert draft.request.json_body == {'username': '{{username}}', 'password': '{{password}}', 'remember': True}
    assert 'fixture-only' not in draft.model_dump_json()
    assert draft.request.headers == []


def test_import_can_parse_headers_and_body_separately():
    head = parse_import(ImportInput(format='headers', text='Content-Type: application/json\nX-Test-Label\nmanual')).drafts[0]
    assert [(item.name, item.value) for item in head.request.headers] == [
        ('content-type', 'application/json'), ('x-test-label', 'manual'),
    ]
    body = parse_import(ImportInput(format='body', text='请求负载：\n{option: "fast", count: 2}')).drafts[0]
    assert body.request.body_mode == 'json'
    assert body.request.json_body == {'option': 'fast', 'count': 2}


def test_response_text_is_not_imported_as_a_request_payload():
    capture = 'Request URL: /login\nRequest method: POST\nResponse\n{"token": "fixture"}'
    draft = parse_import(ImportInput(format='browser', text=capture)).drafts[0]
    assert draft.request.body_mode == 'none'


def test_full_url_must_match_the_authorized_target(monkeypatch):
    config = replace(api_targets.get_settings(), api_test_targets_enabled=True, api_test_targets_json=dumps([TARGET]))
    monkeypatch.setattr(api_targets, 'get_settings', lambda: config)
    targets = api_targets.allowed_targets(8)
    request = WorkspaceRequest(target_id='unconfigured', origin='http://127.0.0.1:8100', method='GET', path='/items/1')
    assert target_for_request(targets, request, None).id == 'local-check'
    assert target_for_request(targets, request, 'local-check').id == 'local-check'

    foreign_url = request.model_copy(update={'origin': 'https://github.com'})
    with pytest.raises(ApiError) as denied:
        target_for_request(targets, foreign_url, None)
    assert denied.value.code == 'API_TEST_TARGET_UNAVAILABLE'
    with pytest.raises(ApiError) as error:
        target_for_request(targets, foreign_url, 'local-check')
    assert error.value.code == 'API_TEST_ORIGIN_MISMATCH'


def test_openapi_generates_normal_and_missing_parameter_requests():
    root = {
        'openapi': '3.0.3',
        'servers': [{'url': 'https://spec.example.test'}],
        'paths': {'/items': {'get': {
            'parameters': [{'name': 'limit', 'in': 'query', 'required': True,
                            'schema': {'type': 'integer', 'minimum': 1, 'example': 4}}],
            'responses': {'200': {'description': 'OK'}, '422': {'description': 'Missing parameter'}},
        }}},
    }
    first, missing, *_ = parse_import(ImportInput(format='openapi', text=dumps(root))).drafts
    assert first.request.query[0].value == '4'
    assert first.request.origin is None
    assert first.request.assertions[0].expected == 200
    assert first.analysis.fields[0].minimum == 1
    assert missing.request.query == []
    assert missing.request.assertions[0].expected == 422


@pytest.mark.parametrize('override', [
    {'origin': 'http://127.0.0.1:8000', 'allow_public_http': True},
    {'origin': 'http://127.0.0.1:0'},
    {'origin': 'http://169.254.169.254', 'address': '169.254.169.254', 'allow_public_http': True},
    {'routes': [{'method': 'GET', 'path': '/items/../admin'}]},
])
def test_target_policy_rejects_platform_ports_and_unsafe_paths(override):
    with pytest.raises(TargetPolicyError):
        parse_target_grants(dumps([TARGET | override]))


def test_public_http_requires_opt_in_and_remains_scoped_to_the_grant(monkeypatch):
    public = TARGET | {
        'id': 'public-login',
        'origin': 'http://93.184.216.34:8090',
        'address': '93.184.216.34',
        'routes': [{'method': 'POST', 'path': '/login/'}],
    }
    with pytest.raises(TargetPolicyError):
        parse_target_grants(dumps([public]))
    with pytest.raises(TargetPolicyError):
        parse_target_grants(dumps([public | {'allow_public_http': True, 'address': '93.184.216.35'}]))
    with pytest.raises(TargetPolicyError):
        parse_target_grants(dumps([public | {'allow_public_http': True, 'origin': 'http://qa.example.test:8090'}]))

    settings = replace(api_targets.get_settings(), api_test_targets_enabled=True,
                       api_test_targets_json=dumps([public | {'allow_public_http': True}]))
    monkeypatch.setattr(api_targets, 'get_settings', lambda: settings)
    target = api_targets.allowed_targets(8)['public-login']
    assert target.connect_origin == 'http://93.184.216.34:8090'
    assert target.permits('POST', '/login/')
    assert not target.permits('GET', '/login/')
    assert not target.permits('POST', '/login')
    assert 'public-login' not in api_targets.allowed_targets(9)


@pytest.mark.parametrize('scheme', ['http', 'https'])
def test_manual_public_read_preserves_scheme_and_request_data(monkeypatch, scheme):
    def dns_answer(host, record_type, *, lifetime, search):
        assert (host, record_type, search) == ('public.example.test.', 'A', False)
        return [SimpleNamespace(address='93.184.216.34')]

    async def response(method, prepared, timeout):
        assert method == 'GET'
        assert prepared.target.connect_origin == scheme + '://93.184.216.34'
        assert prepared.target.sni_hostname == ('public.example.test' if scheme == 'https' else None)
        assert prepared.headers['host'] == 'public.example.test'
        assert prepared.headers['accept'] == 'text/html'
        assert prepared.query == [('page', '2')]
        return api_execution.ResponseData(200, [], 'text/html', b'<html>sample</html>', False, None)

    monkeypatch.setattr(api_targets, 'resolve', dns_answer)
    monkeypatch.setattr(api_execution, 'bounded_transport', response)
    request = WorkspaceRequest(target_id='unconfigured', origin=scheme + '://public.example.test', method='GET',
                               path='/', query=[{'name': 'page', 'value': '2'}], headers=[{'name': 'Accept', 'value': 'text/html'}])
    return_value, _ = api_execution.execute_request(request, 8, EnvironmentContext(None, None, {}), {}, public_read=True)
    assert return_value.status_code == 200
    assert return_value.body == '<html>sample</html>'


def test_public_dns_rejects_mixed_public_and_private_answers(monkeypatch):
    monkeypatch.setattr(api_targets, 'resolve', lambda *args, **kwargs: [
        SimpleNamespace(address='93.184.216.34'), SimpleNamespace(address='127.0.0.1'),
    ])
    with pytest.raises(TargetPolicyError):
        api_targets.resolve_public_read('https://public.example.test', 'GET', '/', 1)
    with pytest.raises(TargetPolicyError):
        api_targets.resolve_public_read('http://127.0.0.1', 'GET', '/', 1)
    with pytest.raises(TargetPolicyError):
        api_targets.resolve_public_read('https://public.example.test:8443', 'GET', '/', 1)


def test_public_route_rejects_write_methods_and_auth_before_execution(monkeypatch):
    monkeypatch.setattr(api_workspace, 'get_settings', lambda: SimpleNamespace(api_test_public_read_enabled=True))
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: None)
    monkeypatch.setitem(app.dependency_overrides, require_session, lambda: SimpleNamespace(user_id=8))
    browser_token = token_urlsafe(32)
    headers = {'Cookie': f'{COOKIE_NAME}={browser_token}', 'X-CSRF-Token': csrf_token(browser_token)}
    base = {'target_id': 'unconfigured', 'origin': 'http://public.example.test', 'path': '/'}
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as client:
        for config in (
            base | {'method': 'POST'},
            base | {'method': 'GET', 'auth': {'kind': 'bearer', 'token': '{{access_token}}'}},
        ):
            result = client.post(BASE + '/debug', headers=headers, json={'request': config, 'public_read': True})
            assert result.status_code == 422
            assert result.json()['code'] == 'API_PUBLIC_READ_INVALID'


def test_chain_supports_thirty_steps_and_keeps_sensitive_extraction_rules():
    case = CaseRecord(
        id=1, name='登录', request=WorkspaceRequest(target_id='local-demo', method='POST', path='/items'),
    )
    step = ScenarioStep(case_id=case.id, extract={'legacy_id': 'id'}, extraction_rules=[
        {'name': 'session_value', 'source': 'json', 'field': 'data.session', 'secret': True},
    ])
    chain = ScenarioInput(name='长链路', steps=[step] * 30)
    planned = plan_step(case, chain.steps[0])
    assert [(item.name, item.field, item.secret) for item in planned.extract] == [
        ('legacy_id', 'id', False), ('session_value', 'data.session', True),
    ]
    with pytest.raises(ValidationError):
        ScenarioInput(name='超出链路步数', steps=[step] * 31)


def test_runner_checks_owner_and_target_before_transport_and_masks_evidence(monkeypatch):
    config = replace(api_targets.get_settings(), api_test_targets_enabled=True, api_test_targets_json=dumps([TARGET]))
    monkeypatch.setattr(api_targets, 'get_settings', lambda: config)
    assert api_targets.allowed_targets(9).get('local-check') is None
    request = WorkspaceRequest.model_validate({
        'target_id': 'local-check', 'method': 'GET', 'path': '/items/{{item_id}}',
        'auth': {'kind': 'bearer', 'token': '{{access_token}}'},
    })
    context = EnvironmentContext('local-check', 'local', {
        'item_id': ScopedValue(1, source='数据集'),
        'access_token': ScopedValue('x42', True, '测试环境', 'local-check'),
    })
    sent = []

    async def response(method, prepared, timeout):
        sent.append((method, prepared.path))
        assert prepared.headers['authorization'] == 'Bearer x42'
        return api_execution.ResponseData(200, [('set-cookie', 'session=x42')], 'application/json',
                                          b'{"value":"prefix-x42"}', False, None)

    monkeypatch.setattr(api_execution, 'bounded_transport', response)
    denied, _ = api_execution.execute_request(request, 9, context, context.variables)
    assert denied.status == 'error'
    invalid = with_public_overrides(context.variables, {'item_id': '../admin'}, '临时输入')
    assert api_execution.execute_request(request, 8, context, invalid)[0].status == 'error'
    assert sent == []
    result, _ = api_execution.execute_request(request, 8, context, context.variables)
    assert sent == [('GET', '/items/1')]
    assert result.status_code == 200
    assert 'x42' not in result.model_dump_json()
    assert {item.source for item in result.variables_used} == {'数据集', '测试环境'}


def test_batch_requires_single_source_and_cannot_override_credentials():
    with pytest.raises(ValidationError):
        BatchInput(name='batch', case_ids=[1], scenario_id=1)
    with pytest.raises(ApiError):
        with_public_overrides({'key': ScopedValue('hidden', True)}, {'key': 'public'}, '数据集')


def test_ai_analysis_sends_schema_and_rejects_unlisted_changes():
    request = WorkspaceRequest(target_id='unconfigured', method='GET', path='/items',
                               query=[{'name': 'status', 'value': 'internal-example'}])
    details = AnalyzeInput(model_config_id=1, request=request, share_metadata=True)
    fields, payload = describe_interface(details)
    assert 'internal-example' not in dumps(payload)
    assert payload['field_descriptions'][0]['name'] == 'status'
    candidate = ProposedCase(name='新增字段', purpose='例子', category='business',
                             changes=[{'location': 'query', 'field': 'outside', 'action': 'set', 'value': 'example'}])
    assert make_proposal(request, candidate, details.evidence, fields, 'unused') is None


def test_import_route_enforces_session_origin_and_csrf(monkeypatch):
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: None)
    options = {'format': 'browser', 'text': '/items/1'}
    with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as client:
        assert client.post(BASE + '/import', json=options).status_code == 401
        monkeypatch.setitem(app.dependency_overrides, require_session, lambda: SimpleNamespace(user_id=8))
        browser_token = token_urlsafe(32)
        headers = {'Cookie': f'{COOKIE_NAME}={browser_token}'}
        assert client.post(BASE + '/import', json=options, headers=headers).json()['code'] == 'CSRF_INVALID'
        headers['X-CSRF-Token'] = csrf_token(browser_token)
        assert client.post(BASE + '/import', json=options, headers={**headers, 'Origin': 'https://invalid.example'}).status_code == 403
        assert client.post(BASE + '/import', json={'format': 'openapi', 'text': '{}'}, headers=headers).status_code == 422
        response = client.post(BASE + '/import', json=options, headers=headers)
        assert response.status_code == 200
        assert response.json()['drafts'][0]['request']['path'] == '/items/1'
