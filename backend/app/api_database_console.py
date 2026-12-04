"""Native MySQL scripts and paged table reads for the project workbench."""

from collections.abc import Iterator
import re
from time import monotonic

import pymysql
from pymysql.connections import Connection
from pymysql.cursors import SSCursor

from .api import ApiError
from .api_database_execution import (
    CURRENT_SCHEMA, DB_READ_TIMEOUT_SECONDS, MAX_RESULT_CHARS, MAX_RESULT_ROWS, READ_ONLY_SESSION, SQL_MODE_QUERY,
    ProjectDatabaseCredentials, display_value, external_connection, external_database_error,
    platform_instance_error,
)


MAX_CONSOLE_SQL_CHARS = 200_000
MAX_NATIVE_RESULTS = 40
CONSOLE_DEADLINE_SECONDS = 120
DELIMITER_LINE = r"^[ \t]*DELIMITER[ \t]+(?P<delimiter>[^ \t\r\n]+)[ \t]*(?:\r?$)"
CLIENT_DIRECTIVE = re.compile(DELIMITER_LINE, re.IGNORECASE | re.MULTILINE)
TABLE_FIELDS = f"""
SELECT COLUMN_NAME, COLUMN_KEY
FROM INFORMATION_SCHEMA.COLUMNS
WHERE {CURRENT_SCHEMA} AND CAST(TABLE_NAME AS BINARY) = CAST(%s AS BINARY)
ORDER BY ORDINAL_POSITION
"""


def mysql_identifier(name: str) -> str:
    quote = chr(96)
    return quote + name.replace(quote, quote * 2) + quote


def read_table_page(
    credentials: ProjectDatabaseCredentials, table: str, page: int, page_size: int,
    column: str | None, keyword: str,
) -> dict:
    with external_connection(credentials) as connection, connection.cursor() as cursor:
        cursor.execute(READ_ONLY_SESSION)
        cursor.execute(TABLE_FIELDS, (table,))
        fields = dict(cursor.fetchall())
        if not fields:
            raise ApiError(404, "PROJECT_DB_TABLE_NOT_FOUND", "当前库中找不到该表，或账号无权查看。")
        if column is not None and column not in fields:
            raise ApiError(422, "PROJECT_DB_COLUMN_NOT_FOUND", "当前表中找不到选定字段。")

        primary = [mysql_identifier(name) for name, kind in fields.items() if kind == "PRI"]
        order = " ORDER BY " + ", ".join(primary) if primary else ""
        where, values = "", ()
        if keyword:
            name = column or next(iter(fields))
            pattern = keyword.replace("=", "==").replace("%", "=%").replace("_", "=_")
            where = f" WHERE CAST({mysql_identifier(name)} AS CHAR) LIKE %s ESCAPE '='"
            values = (f"%{pattern}%",)
        query = f"SELECT * FROM {mysql_identifier(table)}{where}{order} LIMIT %s OFFSET %s"
        stream = connection.cursor(SSCursor)
        try:
            stream.execute(query, (*values, page_size + 1, (page - 1) * page_size))
            columns = [field[0] for field in stream.description]
            rows: list[list] = []
            size = 0
            for raw in stream:
                row = [display_value(value) for value in raw]
                size += _row_size(row)
                if len(rows) == page_size:
                    return {"columns": columns, "rows": rows, "has_more": True, "truncated": False}
                if size > MAX_RESULT_CHARS:
                    return {"columns": columns, "rows": rows, "has_more": False, "truncated": True}
                rows.append(row)
        finally:
            _abandon_cursor(stream)
    return {"columns": columns, "rows": rows, "has_more": False, "truncated": False}


def _protected_sql(mode: str) -> str:
    def quoted(quote: str, escapes: bool) -> str:
        escape = r"\\[\s\S]|" if escapes else ""
        excluded = r"\\" if escapes else ""
        return rf"{quote}(?:{quote}{quote}|{escape}[^{quote}{excluded}])*{quote}"

    modes = set(mode.upper().split(","))
    backslash = "NO_BACKSLASH_ESCAPES" not in modes
    return "|".join((
        quoted("'", backslash), quoted('"', backslash and "ANSI_QUOTES" not in modes),
        quoted(chr(96), False), r"/\*[\s\S]*?\*/", r"\#[^\r\n]*", r"--(?=[\x00-\x20\x7f])[^\r\n]*",
    ))


def _delimited_packets(region: str, delimiter: str, protected: str) -> Iterator[str]:
    if delimiter == ";":
        if region.strip():
            yield region.strip()
        return
    start = 0
    pattern = re.compile(protected + rf"|(?P<end>{re.escape(delimiter)})")
    for found in pattern.finditer(region):
        if found.group("end") is not None:
            packet = region[start:found.start()].strip()
            if packet:
                yield packet
            start = found.end()
    if region[start:].strip():
        yield region[start:].strip()


def native_script_packets(sql: str, mode: str = "") -> Iterator[str]:
    """Let MySQL parse scripts. Only strip the mysql client's DELIMITER directives."""
    if CLIENT_DIRECTIVE.search(sql) is None:
        yield sql
        return
    protected = _protected_sql(mode)
    commands = re.compile(protected + "|" + DELIMITER_LINE, re.IGNORECASE | re.MULTILINE)
    start, delimiter = 0, ";"
    for found in commands.finditer(sql):
        replacement = found.group("delimiter")
        if replacement is not None:
            yield from _delimited_packets(sql[start:found.start()], delimiter, protected)
            start, delimiter = found.end(), replacement
    yield from _delimited_packets(sql[start:], delimiter, protected)


def _verify_instance(connection: Connection, platform_uuid: str) -> None:
    with connection.cursor() as cursor:
        try:
            cursor.execute("SELECT @@GLOBAL.server_uuid")
        except pymysql.OperationalError as error:
            if error.args[:1] == (1193,):  # MySQL-compatible servers can omit server_uuid.
                return
            raise
        if str(cursor.fetchone()[0]).casefold() == platform_uuid.casefold():
            raise platform_instance_error()


def _abandon_cursor(cursor: SSCursor) -> None:
    # An owned connection is about to close; don't drain unread result sets.
    result = cursor._result
    if result is not None and result.unbuffered_active:
        result.unbuffered_active = False
        result.connection = None
    cursor.connection = None


def _row_size(row: list) -> int:
    return sum(len(value) + 8 if isinstance(value, str) else 24 for value in row)


def _time_left(connection: Connection, deadline: float) -> None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    connection._read_timeout = min(DB_READ_TIMEOUT_SECONDS, remaining)


def _result_rows(connection: Connection, cursor: SSCursor, budget: int, deadline: float) -> tuple[list[list], bool, int]:
    rows: list[list] = []
    truncated = False
    while True:
        _time_left(connection, deadline)
        raw = cursor.fetchone()
        if raw is None:
            return rows, truncated, budget
        if truncated or len(rows) >= MAX_RESULT_ROWS:
            truncated = True
            continue
        row = [display_value(value) for value in raw]
        size = _row_size(row)
        if size > budget:
            truncated = True
            continue
        rows.append(row)
        budget -= size


def _elapsed(start: float) -> int:
    return round((monotonic() - start) * 1000)


def run_native_sql(credentials: ProjectDatabaseCredentials, sql: str, platform_uuid: str) -> dict:
    started = monotonic()
    deadline = started + CONSOLE_DEADLINE_SECONDS
    messages: list[dict] = []
    results: list[dict] = []
    status = "finished"
    budget = MAX_RESULT_CHARS
    with external_connection(credentials, native_sql=True) as connection:
        _verify_instance(connection, platform_uuid)
        with connection.cursor() as setup:
            setup.execute(SQL_MODE_QUERY)
            mode = setup.fetchone()[0] or ""
        packets = native_script_packets(sql, mode)
        cursor = connection.cursor(SSCursor)
        operation_started = monotonic()
        try:
            for packet in packets:
                operation_started = monotonic()
                _time_left(connection, deadline)
                cursor.execute(packet)
                while True:
                    index = len(messages) + 1
                    if cursor.description is not None:
                        columns = [column[0] for column in cursor.description]
                        rows, truncated, budget = _result_rows(connection, cursor, budget, deadline)
                        results.append({
                            "columns": columns, "rows": rows, "row_count": len(rows),
                            "truncated": truncated, "duration_ms": _elapsed(operation_started),
                        })
                        message = f"结果 {len(results)} · 返回 {len(rows)} 行" + (" · 已截断" if truncated else "")
                    else:
                        message = f"受影响行数 {max(0, cursor.rowcount)}"
                    messages.append({
                        "index": index, "level": "success", "text": message, "duration_ms": _elapsed(operation_started),
                        "warning_count": cursor.warning_count,
                    })
                    if index >= MAX_NATIVE_RESULTS:
                        if cursor._result.has_next or next(packets, None) is not None:
                            status = "incomplete"
                            messages.append({
                                "index": index + 1, "level": "notice", "text": "已达到结果展示上限，后续结果未读取。",
                                "duration_ms": 0, "warning_count": 0,
                            })
                        break
                    operation_started = monotonic()
                    _time_left(connection, deadline)
                    if not cursor.nextset():
                        break
                if len(messages) >= MAX_NATIVE_RESULTS:
                    break
        except (pymysql.MySQLError, OSError) as error:
            status = "error"
            messages.append({
                "index": len(messages) + 1, "level": "error", "text": external_database_error(error, credentials).message,
                "duration_ms": _elapsed(operation_started), "warning_count": 0,
            })
        finally:
            _abandon_cursor(cursor)
    if not messages:
        raise ApiError(422, "PROJECT_SQL_EMPTY", "请输入一条或多条 MySQL 语句。")
    return {"status": status, "results": results, "messages": messages, "duration_ms": _elapsed(started)}
