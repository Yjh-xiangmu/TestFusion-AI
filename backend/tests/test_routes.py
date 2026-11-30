from dataclasses import replace
import os
from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import SCHEMA_REVISION, get_settings
from app.db import get_db, get_engine, utc_now
from app.main import app
from app.models import AuditLog, LoginLog, LoginThrottle, User, UserSession
from app.security import API_PREFIX, COOKIE_NAME, digest, session_digest
from app.services import AccountConflict, bootstrap_admin


ORIGIN = "http://127.0.0.1:5173"


@pytest.fixture
def mysql_client():
    if os.getenv("TF_TEST_MYSQL") != "1":
        pytest.skip("Set TF_TEST_MYSQL=1 and point settings at an isolated MySQL test schema")
    settings = get_settings()
    if (
        not settings.db_name.endswith("_test")
        or settings.db_host != "127.0.0.1"
        or ORIGIN not in settings.allowed_origins
    ):
        pytest.fail("MySQL tests require a local dedicated _test schema and the default user origin")

    prefix = f"api{uuid4().hex[:11]}"
    peer = f"pytest-{prefix}"
    requests = []
    identities = set()

    def register_data(suffix: str = "user") -> dict[str, str]:
        username = f"{prefix}-{suffix}"
        email = f"{username}@example.com"
        identities.update((username, email))
        return {"username": username, "email": email, "password": token_urlsafe(24)}

    def record_request(response):
        requests.append(response.headers.get("X-Request-ID"))

    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, client=(peer, 50000)) as client:
        client.event_hooks["response"].append(record_request)
        ready = client.get(f"{API_PREFIX}/health/ready")
        assert ready.status_code == 200, "Apply Alembic migrations to the dedicated test schema before running pytest"
        yield client, register_data

    with Session(get_engine()) as db:
        user_ids = select(User.id).where(User.username.like(f"{prefix}-%"))
        db.execute(delete(AuditLog).where(AuditLog.user_id.in_(user_ids) | AuditLog.request_id.in_(requests)))
        db.execute(delete(LoginLog).where(LoginLog.user_id.in_(user_ids) | LoginLog.request_id.in_(requests)))
        db.execute(delete(User).where(User.username.like(f"{prefix}-%")))
        buckets = [digest(f"peer:{peer}"), *(digest(f"identity:{peer}:{identity}") for identity in identities)]
        db.execute(delete(LoginThrottle).where(LoginThrottle.bucket.in_(buckets)))
        db.commit()


def test_liveness_and_unknown_route():
    with TestClient(app) as client:
        assert client.get(f"{API_PREFIX}/health/live").json() == {"status": "alive"}
        missing = client.get(f"{API_PREFIX}/missing")
        assert missing.status_code == 404
        assert missing.json()["request_id"] == missing.headers["x-request-id"]


def test_db_error_response_removes_driver_details(monkeypatch):
    private_detail = token_urlsafe(24)

    def fail_database():
        raise OperationalError(None, None, RuntimeError(private_detail))

    monkeypatch.setitem(app.dependency_overrides, get_db, fail_database)
    with TestClient(app) as client:
        reply = client.get(f"{API_PREFIX}/health/ready")
        assert reply.status_code == 503
        assert reply.json()["code"] == "DATABASE_NOT_READY"
        assert private_detail not in reply.text
        assert reply.json()["request_id"] == reply.headers["x-request-id"]


@pytest.mark.mysql
def test_readiness_uses_mysql_and_tracks_migration(mysql_client):
    client, _ = mysql_client
    assert client.get(f"{API_PREFIX}/health/ready").json() == {
        "status": "ready", "database": "ready", "revision": SCHEMA_REVISION,
    }
    with Session(get_engine()) as db:
        assert db.scalar(text("SELECT DATABASE()")) == get_settings().db_name
        assert db.scalar(text("SELECT VERSION()")).startswith("8.")


@pytest.mark.mysql
def test_registration_persists_and_rejects_both_duplicates(mysql_client):
    client, new_data = mysql_client
    details = new_data()
    response = client.post(f"{API_PREFIX}/auth/register", json=details)
    assert response.status_code == 201
    account = response.json()
    assert set(account) == {"id", "username", "email", "roles", "created_at"}
    assert account["roles"] == ["member"]
    other = new_data("other")
    for duplicate in ({**other, "username": details["username"].upper()}, {**other, "email": details["email"].upper()}):
        conflict = client.post(f"{API_PREFIX}/auth/register", json=duplicate)
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "ACCOUNT_CONFLICT"
    with Session(get_engine()) as db:
        stored = db.get(User, account["id"])
        assert stored.password_hash.startswith("$argon2id$")
        assert stored.password_hash != details["password"]
        assert db.scalar(select(AuditLog.event).where(AuditLog.user_id == stored.id)) == "account_registered"


@pytest.mark.mysql
def test_validation_and_origin_errors_hide_submitted_data(mysql_client):
    client, new_data = mysql_client
    details = new_data()
    denied = client.post(f"{API_PREFIX}/auth/register", json=details, headers={"Origin": "https://outside.example.com"})
    assert denied.status_code == 403
    assert denied.json()["code"] == "ORIGIN_NOT_ALLOWED"
    invalid = client.post(f"{API_PREFIX}/auth/register", json={**details, "email": "invalid", "roles": ["admin"]})
    assert invalid.status_code == 422
    assert set(invalid.json()) == {"code", "message", "request_id"}
    assert details["password"] not in invalid.text


@pytest.mark.mysql
def test_registration_switch_denies_new_account(mysql_client, monkeypatch):
    client, new_data = mysql_client
    settings = replace(get_settings(), registration_enabled=False)
    monkeypatch.setattr("app.api.get_settings", lambda: settings)
    assert client.post(f"{API_PREFIX}/auth/register", json=new_data()).json()["code"] == "REGISTRATION_DISABLED"


def login_with(client: TestClient, details: dict[str, str], *, by_email: bool = False):
    identifier = details["email"] if by_email else details["username"]
    return client.post(f"{API_PREFIX}/auth/login", json={"identifier": identifier.upper(), "password": details["password"]})


@pytest.mark.mysql
def test_member_profile_dashboard_cookie_and_permission_boundaries(mysql_client):
    client, new_data = mysql_client
    for path in ("/me", "/dashboard/summary", "/admin/overview", "/admin/users"):
        assert client.get(f"{API_PREFIX}{path}").status_code == 401
    details = new_data()
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    response = login_with(client, details, by_email=True)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert all(attribute in cookie for attribute in ("httponly", "samesite=strict", "path=/api/v1", "max-age="))
    assert response.headers["cache-control"] == "no-store"
    account = response.json()
    assert client.get(f"{API_PREFIX}/me").json() == account
    assert set(client.get(f"{API_PREFIX}/dashboard/summary").json()["modules"].values()) == {"unavailable"}
    for path in ("/admin/overview", "/admin/users"):
        denied = client.get(f"{API_PREFIX}{path}")
        assert denied.status_code == 403
        assert denied.json()["code"] == "ADMIN_REQUIRED"


@pytest.mark.mysql
def test_logout_requires_csrf_and_old_cookie_is_revoked(mysql_client):
    client, new_data = mysql_client
    details = new_data()
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    assert login.status_code == 200
    token = client.cookies.get(COOKIE_NAME)
    logout = f"{API_PREFIX}/auth/logout"
    assert client.post(logout).status_code == 403
    assert client.get(f"{API_PREFIX}/me").status_code == 200
    csrf_header = {"X-CSRF-Token": login.json()["csrf_token"]}
    assert client.post(logout, headers={**csrf_header, "Origin": "https://outside.example.com"}).status_code == 403
    assert client.post(logout, headers=csrf_header).status_code == 204
    assert client.post(logout).status_code == 204
    assert client.get(f"{API_PREFIX}/me", headers={"Cookie": f"{COOKIE_NAME}={token}"}).status_code == 401
    with Session(get_engine()) as db:
        stored = db.scalar(select(UserSession).where(UserSession.token_digest == session_digest(token)))
        assert stored.revoked_at is not None
        assert stored.token_digest != token


@pytest.mark.mysql
def test_login_expiry_and_rotation(mysql_client):
    client, new_data = mysql_client
    details = new_data()
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    assert login_with(client, details).status_code == 200
    old_token = client.cookies.get(COOKIE_NAME)
    assert login_with(client, details).status_code == 200
    current_token = client.cookies.get(COOKIE_NAME)
    assert current_token != old_token
    assert client.get(f"{API_PREFIX}/me", headers={"Cookie": f"{COOKIE_NAME}={old_token}"}).status_code == 401
    with Session(get_engine()) as db:
        db.execute(update(UserSession).where(UserSession.token_digest == session_digest(current_token)).values(expires_at=utc_now()))
        db.commit()
    assert client.get(f"{API_PREFIX}/me").status_code == 401


@pytest.mark.mysql
def test_bad_password_is_generic_and_identity_rate_limit_applies(mysql_client):
    client, new_data = mysql_client
    details = new_data()
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    for _ in range(5):
        result = login_with(client, {**details, "password": token_urlsafe(24)})
        assert result.status_code == 401
        assert result.json()["code"] == "INVALID_LOGIN"
    blocked = login_with(client, details)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    nonexistent = login_with(client, new_data("missing"))
    assert nonexistent.status_code == 401
    assert nonexistent.json()["code"] == "INVALID_LOGIN"


@pytest.mark.mysql
def test_admin_overview_and_bootstrap_idempotence(mysql_client):
    client, new_data = mysql_client
    regular = new_data("member")
    assert client.post(f"{API_PREFIX}/auth/register", json=regular).status_code == 201
    admin = new_data("admin")
    with Session(get_engine(), expire_on_commit=False) as db:
        with pytest.raises(AccountConflict):
            bootstrap_admin(db, **regular)
        original = bootstrap_admin(db, **admin)
        duplicate = bootstrap_admin(db, **{**admin, "password": token_urlsafe(24)})
        assert original.created and not duplicate.created
        assert original.account_id == duplicate.account_id
    logged_in = login_with(client, admin)
    assert logged_in.status_code == 200
    assert logged_in.json()["roles"] == ["admin"]
    response = client.get(f"{API_PREFIX}/admin/overview")
    assert response.status_code == 200
    overview = response.json()
    assert overview["database"] == "ready"
    assert overview["users"] >= 2
    assert overview["administrators"] >= 1
    assert overview["active_sessions"] >= 1


@pytest.mark.mysql
def test_admin_users_search_paginates_and_returns_only_list_fields(mysql_client):
    client, new_data = mysql_client
    member = new_data("member_one")
    other = new_data("memberxone")
    for details in (member, other):
        assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    admin = new_data("admin")
    with Session(get_engine()) as db:
        bootstrap_admin(db, **admin)
    assert login_with(client, admin).status_code == 200

    path = f"{API_PREFIX}/admin/users"
    prefix = admin["username"].removesuffix("-admin")
    for page, expected in enumerate((admin, other, member), start=1):
        result = client.get(path, params={"q": f" {prefix.upper()} ", "page_size": 1, "page": page})
        assert result.status_code == 200
        body = result.json()
        assert (body["total"], body["page"], body["page_size"]) == (3, page, 1)
        item, = body["items"]
        assert set(item) == {"id", "username", "email", "roles", "created_at", "status"}
        assert item["username"] == expected["username"]
        assert item["status"] == "active"
        assert item["roles"] == (["admin"] if expected is admin else ["member"])

    exact = client.get(path, params={"q": member["email"].upper()}).json()
    assert [item["username"] for item in exact["items"]] == [member["username"]]
    assert exact["total"] == 1
    assert client.get(path, params={"q": f"{prefix}%"}).json()["total"] == 0
    assert client.get(path, params={"q": prefix, "page_size": 3, "page": 2}).json()["items"] == []
    for invalid in ({"page": 0}, {"page_size": 101}, {"q": "x" * 255}):
        assert client.get(path, params=invalid).status_code == 422


@pytest.mark.mysql
def test_admin_can_create_member_and_only_authorized_admins_can_mutate_accounts(mysql_client):
    client, new_data = mysql_client
    path = f"{API_PREFIX}/admin/users"
    member = new_data("member")
    assert client.post(path, json=member).status_code == 401
    assert client.post(f"{path}/1/reset-password", json={"password": member["password"]}).status_code == 401
    existing = client.post(f"{API_PREFIX}/auth/register", json=new_data("existing")).json()
    regular = new_data("regular")
    assert client.post(f"{API_PREFIX}/auth/register", json=regular).status_code == 201
    user_session = login_with(client, regular).json()
    user_csrf = {"X-CSRF-Token": user_session["csrf_token"]}
    assert client.post(path, json=member, headers=user_csrf).status_code == 403
    assert client.post(f"{path}/{existing['id']}/reset-password", json={"password": member["password"]}, headers=user_csrf).status_code == 403

    admin = new_data("admin")
    with Session(get_engine()) as db:
        admin_id = bootstrap_admin(db, **admin).account_id
    csrf = {"X-CSRF-Token": login_with(client, admin).json()["csrf_token"]}
    assert client.post(path, json=member).json()["code"] == "CSRF_INVALID"
    assert client.post(path, json=member, headers={**csrf, "Origin": "https://outside.example.com"}).status_code == 403
    assert client.post(path, json={**member, "roles": ["admin"]}, headers=csrf).status_code == 422
    created = client.post(path, json=member, headers=csrf)
    assert created.status_code == 201
    body = created.json()
    assert body["roles"] == ["member"] and body["status"] == "active"
    assert member["password"] not in created.text and "password_hash" not in body
    assert client.post(path, json=member, headers=csrf).status_code == 409
    with Session(get_engine()) as db:
        audits = db.execute(select(AuditLog.user_id, AuditLog.event).where(
            AuditLog.request_id == created.headers["x-request-id"],
        )).all()
        assert set(audits) == {(admin_id, "admin_created_account"), (body["id"], "account_created_by_admin")}
    assert login_with(client, member).status_code == 200


@pytest.mark.mysql
def test_admin_password_reset_revokes_existing_sessions_and_protects_admin_accounts(mysql_client):
    client, new_data = mysql_client
    member = new_data()
    account = client.post(f"{API_PREFIX}/auth/register", json=member).json()
    cookies = []
    for _ in range(2):
        client.cookies.clear()
        assert login_with(client, member).status_code == 200
        cookies.append({"Cookie": f"{COOKIE_NAME}={client.cookies.get(COOKIE_NAME)}"})

    client.cookies.clear()
    admin = new_data("admin")
    with Session(get_engine()) as db:
        admin_id = bootstrap_admin(db, **admin).account_id
    csrf = {"X-CSRF-Token": login_with(client, admin).json()["csrf_token"]}
    path = f"{API_PREFIX}/admin/users"
    reset = f"{path}/{account['id']}/reset-password"
    new_password = token_urlsafe(24)
    body = {"password": new_password}
    assert client.post(reset, json=body).json()["code"] == "CSRF_INVALID"
    assert client.post(reset, json={"password": "short"}, headers=csrf).status_code == 422
    assert client.post(reset, json={"password": member["password"]}, headers=csrf).json()["code"] == "RESET_PASSWORD_UNCHANGED"
    assert client.post(f"{path}/{admin_id}/reset-password", json=body, headers=csrf).json()["code"] == "RESET_TARGET_NOT_ALLOWED"
    assert client.post(f"{path}/{2**63 - 1}/reset-password", json=body, headers=csrf).status_code == 404
    for cookie in cookies:
        assert client.get(f"{API_PREFIX}/me", headers=cookie).status_code == 200

    changed = client.post(reset, json=body, headers=csrf)
    assert changed.status_code == 204 and not changed.content
    for cookie in cookies:
        assert client.get(f"{API_PREFIX}/me", headers=cookie).status_code == 401
    with Session(get_engine()) as db:
        audits = db.execute(select(AuditLog.user_id, AuditLog.event).where(
            AuditLog.request_id == changed.headers["x-request-id"],
        )).all()
        assert set(audits) == {(admin_id, "admin_reset_password"), (account["id"], "password_reset_by_admin")}
    assert login_with(client, member).status_code == 401
    assert login_with(client, {**member, **body}).status_code == 200
