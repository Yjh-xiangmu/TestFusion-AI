from dataclasses import dataclass
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import utc_now
from .models import AuditLog, LoginLog, LoginThrottle, Role, User, UserSession, user_roles
from .schemas import LoginInput, RegisterInput
from .security import digest, hash_password, session_digest, verify_password


LOGIN_WINDOW = timedelta(minutes=5)
LOGIN_PEER_LIMIT = 20
LOGIN_IDENTIFIER_LIMIT = 5


class AccountConflict(Exception):
    pass


class InvalidLogin(Exception):
    pass


class LoginRateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


@dataclass(frozen=True)
class BootstrapResult:
    account_id: int
    created: bool


def _matching_accounts(db: Session, user: RegisterInput) -> list[User]:
    return list(db.scalars(select(User).where(or_(User.username == user.username, User.email == user.email))))


def _create_account(db: Session, details: RegisterInput, role_name: str, event: str, request_id: str) -> User:
    role = db.get(Role, role_name)
    if role is None:
        raise RuntimeError("The required account role is unavailable")
    user = User(username=details.username, email=str(details.email), password_hash=hash_password(details.password), roles=[role])
    try:
        db.add(user)
        db.flush()
        db.add(AuditLog(user_id=user.id, event=event, request_id=request_id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, "args", ())[:1] == (1062,):
            raise AccountConflict from None
        raise
    return user


def register_account(db: Session, details: RegisterInput, request_id: str) -> User:
    if _matching_accounts(db, details):
        raise AccountConflict
    return _create_account(db, details, "member", "account_registered", request_id)


def bootstrap_admin(db: Session, username: str, email: str, password: str) -> BootstrapResult:
    details = RegisterInput(username=username, email=email, password=password)
    matches = _matching_accounts(db, details)
    if not matches:
        try:
            user = _create_account(db, details, "admin", "admin_bootstrapped", uuid4().hex)
            return BootstrapResult(user.id, True)
        except AccountConflict:
            matches = _matching_accounts(db, details)

    if len(matches) == 1:
        existing = matches[0]
        if existing.username == details.username and existing.email == details.email and any(
            role.name == "admin" for role in existing.roles
        ):
            return BootstrapResult(existing.id, False)
    raise AccountConflict


def _locked_bucket(db: Session, bucket: str, now):
    statement = insert(LoginThrottle).values(bucket=bucket, expires_at=now + LOGIN_WINDOW, failures=0)
    db.execute(statement.on_duplicate_key_update(bucket=statement.inserted.bucket))
    row = db.scalars(select(LoginThrottle).where(LoginThrottle.bucket == bucket).with_for_update()).one()
    if row.expires_at <= now:
        row.failures = 0
        row.expires_at = now + LOGIN_WINDOW
    return row


def normalize_identifier(value: str) -> str:
    identifier = value.strip().lower()
    if "@" in identifier:
        try:
            return validate_email(identifier, check_deliverability=False).normalized.lower()
        except EmailNotValidError:
            pass
    return identifier


def find_session(db: Session, token: str | None) -> UserSession | None:
    if not token or len(token) != 43 or not token.isascii():
        return None
    return db.scalar(
        select(UserSession).join(UserSession.user).where(
            UserSession.token_digest == session_digest(token), UserSession.expires_at > utc_now(),
            UserSession.revoked_at.is_(None), User.status == "active",
        )
    )


def login_account(
    db: Session, details: LoginInput, peer: str, old_token: str | None, ttl_seconds: int, request_id: str,
) -> tuple[User, str]:
    now = utc_now()
    identifier = normalize_identifier(details.identifier)
    peer_bucket = _locked_bucket(db, digest(f"peer:{peer}"), now)
    if peer_bucket.failures >= LOGIN_PEER_LIMIT:
        raise LoginRateLimited(max(1, int((peer_bucket.expires_at - now).total_seconds()) + 1))

    identity_bucket = _locked_bucket(db, digest(f"identity:{peer}:{identifier}"), now)
    if identity_bucket.failures >= LOGIN_IDENTIFIER_LIMIT:
        raise LoginRateLimited(max(1, int((identity_bucket.expires_at - now).total_seconds()) + 1))

    field = User.email if "@" in identifier else User.username
    user = db.scalar(select(User).where(field == identifier))
    verified = verify_password(details.password, user.password_hash if user else None)
    if not verified or user is None or user.status != "active":
        peer_bucket.failures += 1
        identity_bucket.failures += 1
        db.add(LoginLog(result="denied", request_id=request_id))
        db.commit()
        raise InvalidLogin

    identity_bucket.failures = 0
    old_session = find_session(db, old_token)
    if old_session is not None:
        old_session.revoked_at = now
    token = token_urlsafe(32)
    db.add(UserSession(
        user_id=user.id, token_digest=session_digest(token), created_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
    ))
    db.add(LoginLog(user_id=user.id, result="success", request_id=request_id))
    db.commit()
    return user, token


def revoke_session(db: Session, session: UserSession, request_id: str) -> None:
    result = db.execute(
        update(UserSession).where(UserSession.id == session.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=utc_now())
    )
    if result.rowcount == 1:
        db.add(AuditLog(user_id=session.user_id, event="session_revoked", request_id=request_id))
    db.commit()


def overview_counts(db: Session) -> dict[str, int]:
    return {
        "users": db.scalar(select(func.count()).select_from(User)),
        "administrators": db.scalar(select(func.count()).select_from(user_roles).where(user_roles.c.role == "admin")),
        "active_sessions": db.scalar(
            select(func.count()).select_from(UserSession).join(User).where(
                UserSession.expires_at > utc_now(), UserSession.revoked_at.is_(None), User.status == "active",
            )
        ),
    }
