from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from .api_testing import DEMO_TARGET_ID, DEMO_TARGET_NAME, DemoRunRoute, TestRunInput, TestRunResult, run_demo_request
from .config import SCHEMA_REVISION, get_settings
from .db import get_db
from .models import UserSession
from .schemas import (
    Account, AdminOverview, AdminUser, AdminUserPage, AuthenticatedAccount, DashboardSummary,
    LoginInput, NewPassword, RegisterInput,
)
from .security import API_PREFIX, COOKIE_NAME, csrf_token, verify_csrf
from .services import (
    AccountConflict, AccountNotFound, InvalidLogin, LoginRateLimited, PasswordResetForbidden, PasswordUnchanged,
    find_session, list_accounts, login_account, overview_counts, register_account, reset_member_password, revoke_session,
)


router = APIRouter(prefix=API_PREFIX)
Db = Annotated[Session, Depends(get_db)]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers


def require_origin(request: Request) -> None:
    origins = request.headers.getlist("origin")
    if len(origins) != 1 or origins[0] not in get_settings().allowed_origins:
        raise ApiError(403, "ORIGIN_NOT_ALLOWED", "请求来源未获授权。")


def require_session(request: Request, db: Db) -> UserSession:
    session = find_session(db, request.cookies.get(COOKIE_NAME))
    if session is None:
        raise ApiError(401, "AUTH_REQUIRED", "请登录后继续。")
    return session


def require_admin(session: Annotated[UserSession, Depends(require_session)]) -> UserSession:
    if not any(role.name == "admin" for role in session.user.roles):
        raise ApiError(403, "ADMIN_REQUIRED", "此页面仅向管理员开放。")
    return session


def require_csrf(request: Request, token: str) -> None:
    supplied_tokens = request.headers.getlist("x-csrf-token")
    if len(supplied_tokens) != 1 or not verify_csrf(token, supplied_tokens[0]):
        raise ApiError(403, "CSRF_INVALID", "会话校验失败，请刷新页面后重试。")


def require_admin_change(request: Request, session: Annotated[UserSession, Depends(require_admin)]) -> UserSession:
    require_csrf(request, request.cookies[COOKIE_NAME])
    return session


SAME_ORIGIN = Depends(require_origin)
CurrentSession = Annotated[UserSession, Depends(require_session)]
ADMIN_ACCESS = Depends(require_admin)
AdminChange = Annotated[UserSession, Depends(require_admin_change)]


@router.get("/health/live", tags=["health"])
def liveness():
    return {"status": "alive"}


@router.get("/health/ready", tags=["health"])
def readiness(db: Db):
    revisions = db.scalars(text("SELECT version_num FROM alembic_version")).all()
    if revisions != [SCHEMA_REVISION]:
        raise ApiError(503, "DATABASE_NOT_READY", "数据库迁移尚未就绪。")
    return {"status": "ready", "database": "ready", "revision": SCHEMA_REVISION}


@router.post("/auth/register", status_code=201, dependencies=[SAME_ORIGIN], tags=["auth"])
def register(details: RegisterInput, request: Request, db: Db) -> Account:
    if not get_settings().registration_enabled:
        raise ApiError(403, "REGISTRATION_DISABLED", "当前未开放注册。")
    try:
        user = register_account(db, details, request.state.request_id)
    except AccountConflict:
        raise ApiError(409, "ACCOUNT_CONFLICT", "用户名或邮箱已注册。") from None
    return Account.from_user(user)


@router.post("/auth/login", dependencies=[SAME_ORIGIN], tags=["auth"])
def login(details: LoginInput, request: Request, response: Response, db: Db) -> AuthenticatedAccount:
    settings = get_settings()
    try:
        user, token = login_account(
            db, details, request.client.host if request.client else "unknown",
            request.cookies.get(COOKIE_NAME), settings.session_ttl_seconds, request.state.request_id,
        )
    except InvalidLogin:
        raise ApiError(401, "INVALID_LOGIN", "用户名、邮箱或密码不正确。") from None
    except LoginRateLimited as exc:
        raise ApiError(
            429, "LOGIN_RATE_LIMITED", "登录失败次数过多，请稍后再试。",
            {"Retry-After": str(exc.retry_after)},
        ) from None
    response.set_cookie(
        key=COOKIE_NAME, value=token, max_age=settings.session_ttl_seconds, path=API_PREFIX,
        httponly=True, secure=settings.session_secure_cookie, samesite="strict",
    )
    return AuthenticatedAccount(**Account.from_user(user).model_dump(), csrf_token=csrf_token(token))


@router.post("/auth/logout", status_code=204, dependencies=[SAME_ORIGIN], tags=["auth"])
def logout(request: Request, db: Db) -> Response:
    token = request.cookies.get(COOKIE_NAME)
    session = find_session(db, token)
    if token and session is not None:
        require_csrf(request, token)
        revoke_session(db, session, request.state.request_id)
    response = Response(status_code=204)
    response.delete_cookie(
        key=COOKIE_NAME, path=API_PREFIX, httponly=True,
        secure=get_settings().session_secure_cookie, samesite="strict",
    )
    return response


@router.get("/me", tags=["auth"])
def profile(request: Request, session: CurrentSession) -> AuthenticatedAccount:
    token = request.cookies[COOKIE_NAME]
    return AuthenticatedAccount(**Account.from_user(session.user).model_dump(), csrf_token=csrf_token(token))


@router.get("/dashboard/summary", tags=["dashboard"])
def dashboard(_: CurrentSession) -> DashboardSummary:
    return DashboardSummary(modules=dict.fromkeys(("projects", "cases", "plans", "runs", "defects", "reports"), "unavailable"))


@router.get("/api-tests/targets", tags=["api-tests"])
def api_test_targets(_: CurrentSession):
    if get_settings().api_test_demo_available:
        return {"targets": [{"id": DEMO_TARGET_ID, "name": DEMO_TARGET_NAME}]}
    return {"targets": []}


def run_api_test(details: TestRunInput, request: Request, session: CurrentSession) -> TestRunResult:
    require_csrf(request, request.cookies[COOKIE_NAME])
    settings = get_settings()
    if not settings.api_test_demo_available:
        raise ApiError(403, "API_TEST_DEMO_DISABLED", "本地物料演示服务未启用。")
    return run_demo_request(details, session.user_id, settings.api_test_demo_token)


router.add_api_route(
    "/api-tests/run", run_api_test, methods=["POST"], dependencies=[SAME_ORIGIN],
    tags=["api-tests"], route_class_override=DemoRunRoute,
)


@router.get("/admin/overview", dependencies=[ADMIN_ACCESS], tags=["admin"])
def admin_overview(db: Db) -> AdminOverview:
    return AdminOverview(**overview_counts(db))


@router.get("/admin/users", dependencies=[ADMIN_ACCESS], tags=["admin"])
def admin_users(
    db: Db,
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    q: Annotated[str, Query(max_length=254)] = "",
) -> AdminUserPage:
    users, total = list_accounts(db, page, page_size, q.strip())
    return AdminUserPage(
        items=[AdminUser.from_user(user) for user in users],
        total=total, page=page, page_size=page_size,
    )


@router.post("/admin/users", status_code=201, dependencies=[SAME_ORIGIN], tags=["admin"])
def admin_create_user(details: RegisterInput, request: Request, db: Db, admin: AdminChange) -> AdminUser:
    try:
        user = register_account(db, details, request.state.request_id, admin_id=admin.user_id)
    except AccountConflict:
        raise ApiError(409, "ACCOUNT_CONFLICT", "用户名或邮箱已注册。") from None
    return AdminUser.from_user(user)


@router.post("/admin/users/{user_id}/reset-password", status_code=204, dependencies=[SAME_ORIGIN], tags=["admin"])
def admin_reset_password(
    user_id: Annotated[int, Path(ge=1, le=2**63 - 1)], details: NewPassword, request: Request, db: Db, admin: AdminChange,
) -> Response:
    try:
        reset_member_password(db, user_id, details.password, admin.user_id, request.state.request_id)
    except AccountNotFound:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "账号不存在。") from None
    except PasswordResetForbidden:
        raise ApiError(409, "RESET_TARGET_NOT_ALLOWED", "仅可重置普通用户密码。") from None
    except PasswordUnchanged:
        raise ApiError(409, "RESET_PASSWORD_UNCHANGED", "新密码必须与当前密码不同。") from None
    return Response(status_code=204)
