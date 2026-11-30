from dataclasses import replace
import os
from secrets import token_urlsafe
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
from pydantic import ValidationError
import pytest

from app import api_demo, api_testing
from app.api import require_session
from app.config import DEMO_ACTOR_HEADER, DEMO_RESPONSE_HEADER, DEMO_RESPONSE_MARKER, DEMO_TOKEN_HEADER, get_settings
from app.db import get_db
from app.main import app
from app.security import COOKIE_NAME, csrf_token


DEMO_REQUEST = {"target_id": "local-demo", "method": "GET", "path": "/items/1"}
ORIGIN = "http://127.0.0.1:5173"
RUN_URL = "/api/v1/api-tests/run"
TARGETS_URL = "/api/v1/api-tests/targets"


@pytest.mark.parametrize("override", [
    {"target_id": "another"},
    {"path": "http://127.0.0.1:8001/items/1"},
    {"path": "//127.0.0.1:8001/items/1"},
    {"path": "/items/1?include_details=true"},
    {"path": "/items/%31"},
    {"method": "DELETE"},
    {"method": "POST", "path": "/items/1"},
    {"json_body": {}},
    {"method": "POST", "path": "/items", "json_body": {"name": "大" * 1500}},
    {"headers": [{"name": "Host", "value": "127.0.0.1"}]},
    {"headers": [{"name": DEMO_TOKEN_HEADER, "value": "user-input"}]},
    {"headers": [{"name": DEMO_ACTOR_HEADER, "value": "1"}]},
    {"headers": [{"name": "Content-Type", "value": "text/html"}]},
    {"headers": [{"name": "X-Test-Label", "value": " leading"}]},
    {"headers": [{"name": "X-Test-Label", "value": "label\r\nextra"}]},
    {"headers": [{"name": "Accept", "value": "a"}, {"name": "accept", "value": "b"}]},
    {"assertions": [{"kind": "status", "expected": True}]},
    {"assertions": [{"kind": "json_field", "field": "foo..bar", "expected": None}]},
])
def test_run_validation_keeps_the_outbound_request_in_demo_scope(override):
    with pytest.raises(ValidationError):
        api_testing.TestRunInput.model_validate(DEMO_REQUEST | override)


def test_json_assertions_distinguish_missing_null_and_boolean():
    assertions = api_testing.TestRunInput.model_validate(DEMO_REQUEST | {"assertions": [
        {"kind": "status", "expected": 200},
        {"kind": "json_field", "field": "nested.0.present", "expected": None},
        {"kind": "json_field", "field": "nested.0.absent", "expected": None},
        {"kind": "json_field", "field": "nested.0.flags", "expected": [1]},
    ]}).assertions
    results = api_testing.evaluate_assertions(
        assertions, 200, "application/json; charset=utf-8",
        '{"nested":[{"present":null,"flags":[true]}]}', False,
    )
    assert [result.passed for result in results] == [True, True, False, False]
    unavailable = api_testing.evaluate_assertions(assertions, 200, "application/json", "{}", True)
    assert [result.passed for result in unavailable] == [True, False, False, False]


def test_demo_checks_authenticated_actor_and_isolates_created_items(monkeypatch):
    token = token_urlsafe(36)
    monkeypatch.setenv("API_TEST_DEMO_TOKEN", token)
    monkeypatch.setattr(api_demo, "_items", {})
    alice = {DEMO_TOKEN_HEADER: token, DEMO_ACTOR_HEADER: "101"}
    bob = {DEMO_TOKEN_HEADER: token, DEMO_ACTOR_HEADER: "102"}
    with TestClient(api_demo.app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/items/1").status_code == 403
        assert client.get("/items/1", headers={**alice, DEMO_ACTOR_HEADER: "0"}).status_code == 403
        seed = client.get("/items/1?include_details=true", headers={**alice, "X-Test-Label": "check"})
        assert seed.json() == {"id": 1, "name": "示例物料", "details": {"category": "演示"}, "test_label": "check"}
        assert seed.headers[DEMO_RESPONSE_HEADER] == DEMO_RESPONSE_MARKER
        created = client.post("/items", json={"name": "演示物料"}, headers=alice)
        assert created.status_code == 201
        path = f"/items/{created.json()['id']}"
        assert client.get(path, headers=alice).json() == created.json()
        assert client.get(path, headers=bob).status_code == 404


def test_runner_scopes_http_and_returns_bounded_body_without_redirects(monkeypatch):
    token = token_urlsafe(36)
    sent_requests = []

    def handle(request):
        sent_requests.append(request)
        return httpx.Response(
            302, headers={DEMO_RESPONSE_HEADER: DEMO_RESPONSE_MARKER, "Location": "/health"},
            stream=httpx.ByteStream(b"a" * (api_testing.MAX_RESPONSE_BYTES + 5)),
        )

    real_client = httpx.Client

    def fake_client(**arguments):
        assert arguments["trust_env"] is False
        assert arguments["follow_redirects"] is False
        return real_client(**arguments, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(api_testing.httpx, "Client", fake_client)
    details = api_testing.TestRunInput.model_validate(DEMO_REQUEST | {"query": [{"name": "key", "value": "one two"}]})
    result = api_testing.run_demo_request(details, 76, token)
    assert len(sent_requests) == 1
    request = sent_requests[0]
    assert str(request.url) == "http://127.0.0.1:8001/items/1?key=one+two"
    assert request.headers[DEMO_ACTOR_HEADER] == "76"
    assert request.headers[DEMO_TOKEN_HEADER] == token
    assert result.status_code == 302
    assert result.status == "completed" and result.body_truncated
    assert len(result.body) == api_testing.MAX_RESPONSE_BYTES


@pytest.mark.parametrize("kind", ["connect", "timeout", "wrong_marker"])
def test_runner_reports_local_transport_errors_without_debug_details(monkeypatch, kind):
    detail = token_urlsafe(36)

    def transport(_: httpx.Request):
        if kind == "connect":
            raise httpx.ConnectError(detail)
        if kind == "timeout":
            raise httpx.ReadTimeout(detail)
        return httpx.Response(200, stream=httpx.ByteStream(detail.encode()))

    real_client = httpx.Client
    monkeypatch.setattr(
        api_testing.httpx, "Client", lambda **arguments: real_client(**arguments, transport=httpx.MockTransport(transport)),
    )
    result = api_testing.run_demo_request(api_testing.TestRunInput.model_validate(DEMO_REQUEST), 5, token_urlsafe(36))
    assert result.status == "error" and result.status_code is None
    assert result.body == "" and result.assertions == []
    assert detail not in result.model_dump_json()
    assert ("超时" in result.error) == (kind == "timeout")


def test_api_test_endpoints_require_session_origin_csrf_and_explicit_config(monkeypatch):
    original_settings = get_settings()
    settings = replace(original_settings, api_test_demo_enabled=True, api_test_demo_token=token_urlsafe(36))
    monkeypatch.setattr("app.api.get_settings", lambda: settings)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: None)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        assert client.get(TARGETS_URL).status_code == 401
        assert client.post(RUN_URL, json=DEMO_REQUEST).status_code == 401
        monkeypatch.setitem(app.dependency_overrides, require_session, lambda: SimpleNamespace(user_id=76))
        browser_token = token_urlsafe(32)
        browser_headers = {"Cookie": f"{COOKIE_NAME}={browser_token}"}
        assert client.get(TARGETS_URL, headers=browser_headers).json() == {
            "targets": [{"id": "local-demo", "name": "本地物料演示服务"}],
        }
        assert client.post(RUN_URL, json=DEMO_REQUEST, headers=browser_headers).json()["code"] == "CSRF_INVALID"
        browser_headers["X-CSRF-Token"] = csrf_token(browser_token)
        assert client.post(RUN_URL, json=DEMO_REQUEST, headers={**browser_headers, "Origin": "https://wrong.example.com"}).json()["code"] == "ORIGIN_NOT_ALLOWED"

        def stub_runner(details, actor_id, token):
            assert details.path == "/items/1"
            assert actor_id == 76 and token == settings.api_test_demo_token
            return api_testing.TestRunResult(status="completed", status_code=200, duration_ms=1)

        monkeypatch.setattr("app.api.run_demo_request", stub_runner)
        result = client.post(RUN_URL, json=DEMO_REQUEST, headers=browser_headers)
        assert result.status_code == 200 and result.json()["status"] == "completed"
        settings = replace(settings, api_test_demo_token="")
        assert client.get(TARGETS_URL, headers=browser_headers).json() == {"targets": []}
        assert client.post(RUN_URL, json=DEMO_REQUEST, headers=browser_headers).json()["code"] == "API_TEST_DEMO_DISABLED"


def test_run_rejects_an_oversize_body_before_json_parsing():
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(RUN_URL, content=b" " * (api_testing.MAX_RUN_REQUEST_BYTES + 1))
        assert response.status_code == 413


@pytest.mark.api_demo
def test_authorized_live_loopback_demo_http():
    if os.getenv("TF_TEST_API_DEMO") != "1":
        pytest.skip("Set TF_TEST_API_DEMO=1 only when the protected project demo HTTP process is running")
    token = os.getenv("API_TEST_DEMO_TOKEN", "")
    if not get_settings().api_test_demo_available or not token:
        pytest.fail("The protected demo profile and session token must be supplied to this opt-in test")

    details = api_testing.TestRunInput.model_validate(DEMO_REQUEST | {"assertions": [
        {"kind": "status", "expected": 200},
        {"kind": "json_field", "field": "id", "expected": 1},
    ]})
    result = api_testing.run_demo_request(details, 2**63 - 1, token)
    assert result.status == "passed"
