"""Short-lived connections to business MySQL servers configured in a project."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv6Address, ip_address
import logging
from math import isfinite
import re
import socket
from threading import BoundedSemaphore
from time import monotonic

import pymysql
from pymysql.connections import Connection
from pymysql.constants import CLIENT
from pymysql.cursors import SSCursor

from .api import ApiError
from .api_database_sql import WRITE_VERBS, validate_sql
from .config import get_settings


MAX_RESULT_ROWS = 200
MAX_RESULT_CHARS = 512_000
MAX_CELL_CHARS = 8_192
MAX_SQL_CHARS = 32_000
DB_CONNECT_TIMEOUT_SECONDS = 15
DB_READ_TIMEOUT_SECONDS = 30
DB_WRITE_TIMEOUT_SECONDS = 30
SYSTEM_SCHEMAS = frozenset({"mysql", "information_schema", "performance_schema", "sys"})
SQL_MODE_QUERY = "SELECT @@SESSION.sql_mode"
READ_ONLY_SESSION = "SET SESSION TRANSACTION READ ONLY"
CURRENT_SCHEMA = """(
    CAST(TABLE_SCHEMA AS BINARY) = CAST(DATABASE() AS BINARY)
    OR (@@lower_case_table_names <> 0 AND CAST(LOWER(TABLE_SCHEMA) AS BINARY) = CAST(LOWER(DATABASE()) AS BINARY))
)"""
TABLE_COLUMNS_QUERY = """
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY{comment_column}
FROM INFORMATION_SCHEMA.COLUMNS
WHERE {schema}
ORDER BY TABLE_NAME, ORDINAL_POSITION
"""
TABLE_COMMENTS_QUERY = f"""
SELECT TABLE_NAME, TABLE_COMMENT
FROM INFORMATION_SCHEMA.TABLES
WHERE {CURRENT_SCHEMA}
"""
REFERENCED_SCHEMA = CURRENT_SCHEMA.replace("TABLE_SCHEMA", "REFERENCED_TABLE_SCHEMA")
FOREIGN_KEYS_QUERY = f"""
SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
WHERE {CURRENT_SCHEMA} AND {REFERENCED_SCHEMA} AND REFERENCED_COLUMN_NAME IS NOT NULL
ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
"""
logger = logging.getLogger("testfusion.project_database")
external_slots = BoundedSemaphore(4)
Address = IPv4Address | IPv6Address


@dataclass(frozen=True)
class ProjectDatabaseTarget:
    host: str
    port: int
    database_name: str | None


@dataclass(frozen=True)
class ProjectDatabaseCredentials:
    target: ProjectDatabaseTarget
    username: str
    password: str = field(repr=False)


def normalize_host(host: str) -> str:
    host = host.removeprefix("[").removesuffix("]").rstrip(".")
    if "%" in host:
        raise ValueError("请输入主机名或 IPv4、IPv6 地址，不带 URL、端口或网络接口。")
    try:
        return str(ip_address(host))
    except ValueError:
        pass
    try:
        labels = host.encode("idna").decode("ascii").lower().split(".")
    except UnicodeError:
        labels = []
    if not labels or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
        raise ValueError("请输入有效的 MySQL 主机名或 IP 地址。")
    name = ".".join(labels)
    if len(name) > 253:
        raise ValueError("MySQL 主机名过长。")
    return name


def normalize_address(value: str) -> Address:
    address = ip_address(value)
    return (address.ipv4_mapped or address) if isinstance(address, IPv6Address) else address


def resolve_host(host: str, port: int) -> list[Address]:
    try:
        return [normalize_address(host)]
    except ValueError:
        pass
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        raise ApiError(422, "PROJECT_DB_HOST_NOT_FOUND", "无法解析 MySQL 主机地址，请检查主机名或 DNS。") from None
    return list(dict.fromkeys(normalize_address(item[4][0]) for item in answers))


def _is_local(host: str, addresses: list[Address]) -> bool:
    return host.casefold().rstrip(".") == "localhost" or any(ip.is_loopback for ip in addresses)


def _check_platform_target(
    target: ProjectDatabaseTarget, addresses: list[Address] | None, *, whole_instance: bool = False,
) -> None:
    settings = get_settings()
    name = (target.database_name or "").casefold()
    protected = name in {settings.db_name.casefold(), "testfusion_ai"} or name.startswith("testfusion_ai_")
    if not (protected or whole_instance) or target.port != settings.db_port:
        return
    error = platform_instance_error() if whole_instance else ApiError(403, "PROJECT_DB_PLATFORM_TARGET", "不允许连接平台自身数据库。")
    platform_host = normalize_host(settings.db_host)
    if target.host == platform_host:
        raise error
    candidate = addresses if addresses is not None else resolve_host(target.host, target.port)
    platform = resolve_host(platform_host, settings.db_port)
    if set(candidate).intersection(platform) or _is_local(target.host, candidate) and _is_local(platform_host, platform):
        raise error
    if _is_local(platform_host, platform) or _is_local(target.host, candidate):
        local_host = socket.gethostname()
        local_addresses = resolve_host(local_host, target.port)
        other = candidate if _is_local(platform_host, platform) else platform
        if set(other).intersection(local_addresses):
            raise error


def platform_instance_error() -> ApiError:
    return ApiError(403, "PROJECT_DB_PLATFORM_INSTANCE", "原生 SQL 需要连接与 TestFusion 平台数据库分开的 MySQL 实例。")


def validate_target(target: ProjectDatabaseTarget, *, resolve: bool = False, native_sql: bool = False) -> list[Address]:
    """Validate saves and check the resolved address again before each external connection."""
    settings = get_settings()
    if target.database_name is not None and target.database_name.casefold() in SYSTEM_SCHEMAS:
        raise ApiError(403, "PROJECT_DB_SYSTEM_SCHEMA", "请选择外部业务数据库。")
    if resolve:
        endpoint = f"[{target.host}]:{target.port}" if ":" in target.host else f"{target.host}:{target.port}"
        permitted = {item.strip().lower() for item in settings.api_project_database_targets.split(",") if item.strip()}
        if (permitted or settings.app_env == "production") and endpoint not in permitted:
            raise ApiError(403, "PROJECT_DB_TARGET_DENIED", "此 MySQL 地址未加入平台的授权数据库地址。")
    addresses = resolve_host(target.host, target.port) if resolve else None
    _check_platform_target(target, addresses, whole_instance=native_sql)
    if resolve:
        if not addresses or any(
            ip.is_unspecified or ip.is_multicast or ip.is_link_local or (ip.is_reserved and not ip.is_loopback)
            for ip in addresses
        ):
            raise ApiError(403, "PROJECT_DB_TARGET_DENIED", "此地址无法用作外部 MySQL 主机。")
    return addresses or []


def external_database_error(exc: Exception, credentials: ProjectDatabaseCredentials, *, connecting: bool = False) -> ApiError:
    code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else None
    if code in {1044, 1045, 1130, 1142, 1143, 1227, 1698}:
        return ApiError(422, "PROJECT_DB_ACCESS_DENIED", f"MySQL 拒绝访问（{code}），请检查用户名、密码及数据库账号权限。")
    if code == 1049:
        return ApiError(422, "PROJECT_DB_UNKNOWN_SCHEMA", "MySQL 找不到指定的数据库（1049）。")
    original = getattr(exc, "original_exception", None)
    timeout = (
        isinstance(exc, TimeoutError) or isinstance(original, TimeoutError)
        or code in {2003, 2013} and "timed out" in str(exc).lower()
    )
    if code in {1205, 1317, 1969, 3024} or timeout:
        message = "连接外部 MySQL 超时，请检查主机、端口和网络。"
        if not connecting:
            message = "等待外部 MySQL 响应超时。"
        return ApiError(504, "PROJECT_DB_TIMEOUT", message)
    if code in {2002, 2003, 2005, 2006, 2012, 2013, 2055} or isinstance(exc, OSError):
        return ApiError(502, "PROJECT_DB_UNREACHABLE", "无法连接外部 MySQL 或连接已中断，请检查主机、端口和服务状态。")
    if code in {1251, 2026, 2059, 2061}:
        return ApiError(502, "PROJECT_DB_HANDSHAKE", f"MySQL 认证方式或 TLS 握手失败（{code}）。")
    if isinstance(exc, pymysql.MySQLError) and code is not None:
        detail = str(exc.args[1]) if len(exc.args) > 1 else ""
        if credentials.password:
            detail = detail.replace(credentials.password, "••••")
        detail = " ".join(detail.split())[:450]
        return ApiError(422, "PROJECT_DB_SQL_ERROR", f"MySQL {code} · {detail}" if detail else f"MySQL 错误（{code}）。")
    logger.warning("External MySQL operation failed type=%s", type(exc).__name__)
    return ApiError(502, "PROJECT_DB_ERROR", "外部 MySQL 操作失败，请检查服务器与连接配置。")


@contextmanager
def external_connection(
    credentials: ProjectDatabaseCredentials, *, native_sql: bool = False,
) -> Iterator[Connection]:
    if not external_slots.acquire(blocking=False):
        raise ApiError(429, "PROJECT_DB_BUSY", "当前外部数据库操作较多，请稍后重试。")
    connection = None
    try:
        target = credentials.target
        addresses = validate_target(target, resolve=True, native_sql=native_sql)
        connect_deadline = monotonic() + DB_CONNECT_TIMEOUT_SECONDS
        for index, address in enumerate(addresses):
            remaining = connect_deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            try:
                connection = pymysql.connect(
                    host=str(address), port=target.port, database=target.database_name,
                    user=credentials.username, password=credentials.password.encode("utf-8"),
                    charset="utf8mb4", collation="utf8mb4_general_ci",
                    connect_timeout=remaining, read_timeout=DB_READ_TIMEOUT_SECONDS,
                    write_timeout=DB_WRITE_TIMEOUT_SECONDS, autocommit=native_sql,
                    client_flag=CLIENT.MULTI_STATEMENTS if native_sql else 0,
                    local_infile=False,
                )
                break
            except pymysql.OperationalError as exc:
                if exc.args[:1] != (2003,) or index == len(addresses) - 1:
                    raise
        yield connection
    except ApiError:
        raise
    except Exception as exc:
        raise external_database_error(exc, credentials, connecting=connection is None) from None
    finally:
        if connection is not None:
            with suppress(pymysql.MySQLError, OSError):
                connection.close()
        external_slots.release()


def test_project_connection(credentials: ProjectDatabaseCredentials) -> str:
    with external_connection(credentials) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT VERSION()")
        return str(cursor.fetchone()[0])


def inspect_project_tables(credentials: ProjectDatabaseCredentials) -> list[dict]:
    return project_database_schema(credentials)[1]


def _read_schema_columns(cursor: SSCursor, *, include_comments: bool = False) -> dict[str, list[dict]]:
    selection = ", COLUMN_COMMENT" if include_comments else ""
    cursor.execute(TABLE_COLUMNS_QUERY.format(comment_column=selection, schema=CURRENT_SCHEMA))
    tables: dict[str, list[dict]] = {}
    for table, column, kind, nullable, key, *comment in cursor:
        field = {"name": column, "type": kind, "nullable": nullable == "YES", "key": key}
        if comment and comment[0]:
            field["comment"] = comment[0][:1000]
        tables.setdefault(table, []).append(field)
    return tables


def project_database_schema(credentials: ProjectDatabaseCredentials) -> tuple[str, list[dict]]:
    with external_connection(credentials) as connection, connection.cursor(SSCursor) as cursor:
        cursor.execute(READ_ONLY_SESSION)
        tables = _read_schema_columns(cursor)
        version = connection.get_server_info()
    return version, [{"name": name, "columns": columns} for name, columns in tables.items()]


def project_database_knowledge_schema(credentials: ProjectDatabaseCredentials) -> dict:
    """Read structure and existing documentation from the selected schema."""
    with external_connection(credentials) as connection, connection.cursor(SSCursor) as cursor:
        cursor.execute(READ_ONLY_SESSION)
        columns = _read_schema_columns(cursor, include_comments=True)
        cursor.execute(TABLE_COMMENTS_QUERY)
        comments = {table: note[:1000] for table, note in cursor if note and table in columns}
        cursor.execute(FOREIGN_KEYS_QUERY)
        foreign_keys: dict[tuple[str, str, str], list[dict]] = {}
        for table, constraint, column, other, referenced in cursor:
            foreign_keys.setdefault((table, constraint, other), []).append({"from_column": column, "to_column": referenced})
        version = connection.get_server_info()
    visible = {table: {column["name"] for column in fields} for table, fields in columns.items()}
    return {
        "mysql_version": version,
        "tables": [{"name": name, "columns": fields, "comment": comments.get(name, "")} for name, fields in columns.items()],
        "foreign_keys": [
            {"from_table": table, "to_table": other, "columns": pairs, "name": constraint, "source": "foreign_key"}
            for (table, constraint, other), pairs in foreign_keys.items()
            if all(
                pair["from_column"] in visible.get(table, ()) and pair["to_column"] in visible.get(other, ())
                for pair in pairs
            )
        ],
    }


def display_value(value):
    if isinstance(value, bytes):
        return "0x" + value[: (MAX_CELL_CHARS - 2) // 2].hex() + ("…" if len(value) > (MAX_CELL_CHARS - 2) // 2 else "")
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (Decimal, timedelta)):
        return str(value)
    if (isinstance(value, int) and abs(value) > 2**53 - 1) or (isinstance(value, float) and not isfinite(value)):
        return str(value)
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[:MAX_CELL_CHARS] + "…"
    return value


def _read_rows(cursor: SSCursor) -> tuple[list[list], bool]:
    rows: list[list] = []
    chars = 0
    for raw in cursor:
        if len(rows) == MAX_RESULT_ROWS:
            return rows, True
        row = [display_value(value) for value in raw]
        chars += sum(len(value) if isinstance(value, str) else 24 for value in row)
        if chars > MAX_RESULT_CHARS:
            return rows, True
        rows.append(row)
    return rows, False


def _close_query_cursor(cursor: SSCursor) -> None:
    # Each query owns its connection. Don't drain the rest of a truncated result on cursor close.
    result = cursor._result
    if result is not None and result.unbuffered_active:
        result.unbuffered_active = False
        result.connection = None
    cursor.close()


def execute_project_sql(credentials: ProjectDatabaseCredentials, sql: str, *, read_only: bool = True) -> dict:
    selected = credentials.target.database_name
    if selected is None:
        raise ApiError(422, "PROJECT_DB_CONNECTION_INCOMPLETE", "请先为 SQL 执行器选择业务数据库。")
    with external_connection(credentials) as connection:
        with connection.cursor() as setup:
            setup.execute(SQL_MODE_QUERY)
            sql_mode = setup.fetchone()[0] or ""
            verb = validate_sql(sql, selected, read_only=read_only, sql_mode=sql_mode)
            writes = verb in WRITE_VERBS
            if not writes:
                setup.execute(READ_ONLY_SESSION)

        started = monotonic()
        cursor = connection.cursor(SSCursor)
        try:
            cursor.execute(sql)
            columns = [column[0] for column in cursor.description or ()]
            rows, truncated = _read_rows(cursor) if columns else ([], False)
            affected = cursor.rowcount if writes else None
            if writes:
                connection.commit()
        finally:
            _close_query_cursor(cursor)
    return {
        "columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated,
        "affected_rows": affected, "duration_ms": round((monotonic() - started) * 1000),
    }
