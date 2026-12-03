from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
import os
import re

from dotenv import dotenv_values
from sqlalchemy import URL


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_REVISION = "0008_api_project_databases"
DEFAULT_ORIGINS = "http://127.0.0.1:5173,http://127.0.0.1:5174"
DEMO_RESPONSE_HEADER = "X-TestFusion-Demo"
DEMO_RESPONSE_MARKER = "local-items-v1"
DEMO_TOKEN_HEADER = "X-TestFusion-Demo-Token"
DEMO_ACTOR_HEADER = "X-TestFusion-Actor"


class DatabaseConfigurationError(ValueError):
    pass


def as_bool(value: str, name: str) -> bool:
    if value.strip().lower() in {"1", "true"}:
        return True
    if value.strip().lower() in {"0", "false"}:
        return False
    raise ValueError(f"{name} must be true or false")


def valid_demo_token(token: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) is not None


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = field(repr=False)
    migration_user: str = ""
    migration_password: str = field(default="", repr=False)
    app_env: str = "development"
    registration_enabled: bool = True
    session_secure_cookie: bool = False
    session_ttl_seconds: int = 8 * 60 * 60
    allowed_origins: frozenset[str] = frozenset(DEFAULT_ORIGINS.split(","))
    api_test_demo_enabled: bool = False
    api_test_demo_token: str = field(default="", repr=False)
    api_test_local_send_enabled: bool = True
    api_test_allow_private_direct: bool = True
    api_test_public_read_enabled: bool = False
    api_test_targets_enabled: bool = False
    api_test_targets_json: str = field(default="[]", repr=False)
    api_project_database_targets: str = ""

    @property
    def api_test_demo_available(self) -> bool:
        return self.api_test_demo_enabled and valid_demo_token(self.api_test_demo_token)

    def url(self, *, migration: bool = False) -> URL:
        user, password = self.db_user, self.db_password
        if migration and self.migration_user:
            user, password = self.migration_user, self.migration_password
        if not user or not password:
            raise DatabaseConfigurationError("MySQL credentials are required")
        return URL.create(
            "mysql+pymysql", username=user, password=password, host=self.db_host,
            port=self.db_port, database=self.db_name, query={"charset": "utf8mb4"},
        )


@lru_cache
def get_settings() -> Settings:
    env_file = Path(os.environ.get("TF_ENV_FILE", PROJECT_ROOT / ".env"))
    values = {**dotenv_values(env_file, interpolate=False), **os.environ}
    db_name = values.get("DB_NAME") or "testfusion_ai"
    if not re.fullmatch(r"testfusion_ai(?:_[a-z0-9_]+)?", db_name) or len(db_name) > 64:
        raise ValueError("DB_NAME must be a dedicated testfusion_ai schema")

    migration_user = values.get("MIGRATION_DB_USER") or ""
    migration_password = values.get("MIGRATION_DB_PASSWORD") or ""
    if bool(migration_user) != bool(migration_password):
        raise ValueError("Both migration credentials must be supplied together")
    if as_bool(values.get("REGISTRATION_REVIEW_REQUIRED") or "false", "REGISTRATION_REVIEW_REQUIRED"):
        raise ValueError("Registration review is unavailable in phase 1")

    origins = frozenset(
        origin.strip() for origin in (values.get("APP_ALLOWED_ORIGINS") or DEFAULT_ORIGINS).split(",")
        if origin.strip()
    )
    for origin in origins:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or origin != f"{parsed.scheme}://{parsed.netloc}" or parsed.username:
            raise ValueError("APP_ALLOWED_ORIGINS must contain explicit browser origins")
    if not origins:
        raise ValueError("APP_ALLOWED_ORIGINS requires at least one explicit browser origin")

    ttl = int(values.get("SESSION_TTL_SECONDS") or 8 * 60 * 60)
    port = int(values.get("DB_PORT") or 3306)
    if not 60 <= ttl <= 86400 or not 1 <= port <= 65535:
        raise ValueError("Session TTL or MySQL port is outside the allowed range")

    app_env = (values.get("APP_ENV") or "development").strip().lower()
    dev_default = "true" if app_env == "development" else "false"

    return Settings(
        db_host=values.get("DB_HOST") or "127.0.0.1", db_port=port,
        db_name=db_name, db_user=values.get("DB_USER") or "",
        db_password=values.get("DB_PASSWORD") or "", migration_user=migration_user,
        migration_password=migration_password, app_env=app_env,
        registration_enabled=as_bool(values.get("REGISTRATION_ENABLED") or "true", "REGISTRATION_ENABLED"),
        session_secure_cookie=as_bool(values.get("SESSION_SECURE_COOKIE") or "false", "SESSION_SECURE_COOKIE"),
        session_ttl_seconds=ttl, allowed_origins=origins,
        api_test_demo_enabled=as_bool(values.get("API_TEST_DEMO_ENABLED") or "false", "API_TEST_DEMO_ENABLED"),
        api_test_demo_token=values.get("API_TEST_DEMO_TOKEN") or "",
        api_test_local_send_enabled=as_bool(values.get("API_TEST_LOCAL_SEND_ENABLED") or dev_default, "API_TEST_LOCAL_SEND_ENABLED"),
        api_test_allow_private_direct=as_bool(values.get("API_TEST_ALLOW_PRIVATE_DIRECT") or dev_default, "API_TEST_ALLOW_PRIVATE_DIRECT"),
        api_test_public_read_enabled=as_bool(values.get("API_TEST_PUBLIC_read_enabled") or values.get("API_TEST_PUBLIC_READ_ENABLED") or "false", "API_TEST_PUBLIC_READ_ENABLED"),
        api_test_targets_enabled=as_bool(values.get("API_TEST_TARGETS_ENABLED") or "false", "API_TEST_TARGETS_ENABLED"),
        api_test_targets_json=values.get("API_TEST_TARGETS_JSON") or "[]",
        api_project_database_targets=values.get("API_PROJECT_DATABASE_TARGETS") or "",
    )
