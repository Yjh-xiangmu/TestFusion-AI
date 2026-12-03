"""Validate the SQL console's supported MySQL statements before sending them."""

from dataclasses import dataclass
from functools import lru_cache
import re

from .api import ApiError


READ_VERBS = frozenset({"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"})
WRITE_VERBS = frozenset({"INSERT", "UPDATE", "DELETE"})
EXECUTION_MODIFIERS = frozenset({"LOW_PRIORITY", "HIGH_PRIORITY", "DELAYED", "IGNORE", "INTO", "QUICK"})
TABLE_LIST_END = frozenset({
    "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "WINDOW", "QUALIFY", "UNION", "INTERSECT",
    "EXCEPT", "SET", "VALUES", "VALUE", "FOR", "RETURNING",
})
BLOCKED_WORDS = frozenset({
    "OUTFILE", "DUMPFILE", "PROCEDURE", "ANALYZE", "LOCK", "KILL", "DROP", "TRUNCATE",
    "ALTER", "GRANT", "REVOKE", "FLUSH", "DELAYED", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK",
    "RELEASE_ALL_LOCKS", "IS_FREE_LOCK", "IS_USED_LOCK", "SLEEP", "BENCHMARK",
    "MASTER_POS_WAIT", "SOURCE_POS_WAIT", "WAIT_FOR_EXECUTED_GTID_SET", "WAIT_UNTIL_SQL_THREAD_AFTER_GTIDS",
})


@dataclass(frozen=True)
class Token:
    kind: str
    value: str

    @property
    def keyword(self) -> str:
        return self.value.upper() if self.kind == "word" else ""

    @property
    def identifier(self) -> bool:
        return self.kind in ("word", "identifier")


def invalid_sql(message: str) -> ApiError:
    return ApiError(422, "PROJECT_SQL_UNSUPPORTED", message)


@lru_cache(maxsize=4)
def token_pattern(ansi_quotes: bool, no_backslash: bool) -> re.Pattern:
    backtick = chr(96)

    def quoted(quote: str, escapes: bool) -> str:
        escape = r"\\[\s\S]|" if escapes else ""
        excluded = r"\\" if escapes else ""
        return rf"{quote}(?:{quote}{quote}|{escape}[^{quote}{excluded}])*{quote}"

    words = r"[a-zA-Z0-9_$\u0080-\uffff]+"
    identifiers = quoted(backtick, False)
    if ansi_quotes:
        identifiers += "|" + quoted('"', False)
    strings = quoted("'", not no_backslash)
    if not ansi_quotes:
        strings += "|" + quoted('"', not no_backslash)
    return re.compile(
        r"(?P<space>[ \t\r\n\f\v]+)|(?P<line>\#[^\r\n]*|--(?=[\x00-\x20\x7f])[^\r\n]*)"
        rf"|(?P<block>/\*[\s\S]*?\*/)|(?P<identifier>{identifiers})|(?P<string>{strings})"
        rf"|(?P<word>{words})|(?P<symbol>[.,;()*+=<>!%/:&|^~?\-])"
    )


def tokenize(sql: str, sql_mode: str) -> list[Token]:
    modes = frozenset(sql_mode.upper().split(","))
    pattern = token_pattern("ANSI_QUOTES" in modes, "NO_BACKSLASH_ESCAPES" in modes)
    tokens: list[Token] = []
    position = 0
    while position < len(sql):
        match = pattern.match(sql, position)
        if match is None:
            raise invalid_sql("SQL 含有未闭合的引号或不支持的字符。")
        position = match.end()
        kind, value = match.lastgroup, match.group()
        if kind == "block":
            if "/*" in value[2:] or value.upper().startswith(("/*!", "/*M!", "/*+")):
                raise invalid_sql("SQL 执行器禁用嵌套注释、可执行注释和优化器提示。")
            continue
        if kind in {"space", "line"}:
            continue
        if kind == "identifier":
            quote = value[0]
            value = value[1:-1].replace(quote * 2, quote)
        if kind == "symbol" and value == "/" and sql.startswith("*", position):
            raise invalid_sql("SQL 含有未闭合的注释。")
        tokens.append(Token(kind, value))
    if tokens and tokens[-1] == Token("symbol", ";"):
        tokens.pop()
    if not tokens or Token("symbol", ";") in tokens:
        raise invalid_sql("每次只能执行一条 SQL，可在语句末尾添加一个分号。")
    return tokens


def symbol(tokens: list[Token], index: int, value: str) -> bool:
    return index < len(tokens) and tokens[index] == Token("symbol", value)


def require_schema(selected: str, token: Token) -> None:
    if not token.identifier or token.value != selected:
        raise invalid_sql("SQL 只能访问当前连接选定的数据库。")


def check_table(tokens: list[Token], index: int, selected: str) -> int:
    if index < len(tokens) and symbol(tokens, index + 1, "."):
        require_schema(selected, tokens[index])
        return index + 3
    return index + 1


def check_show(tokens: list[Token], selected: str) -> None:
    index = 1
    while index < len(tokens) and tokens[index].keyword in {"FULL", "EXTENDED"}:
        index += 1
    kind = tokens[index].keyword if index < len(tokens) else ""
    tail = tokens[index + 1:]
    if kind == "TABLE" and tail and tail[0].keyword == "STATUS":
        tail = tail[1:]
    elif kind in {"COLUMNS", "FIELDS", "INDEX", "INDEXES", "KEYS"}:
        if len(tail) < 2 or tail[0].keyword not in {"FROM", "IN"}:
            raise invalid_sql("请在 SHOW 语句中指定当前数据库的表。")
        tail = tail[check_table(tail, 1, selected):]
    elif kind == "CREATE" and len(tail) >= 2 and tail[0].keyword in {"TABLE", "VIEW"}:
        end = check_table(tail, 1, selected)
        if end == len(tail):
            return
        raise invalid_sql("请在 SHOW 语句中指定当前数据库的表。")
    elif kind != "TABLES":
        raise invalid_sql("SHOW 只支持查看当前数据库的表、字段、索引和建表定义。")
    if tail and tail[0].keyword in {"FROM", "IN"}:
        if len(tail) < 2:
            raise invalid_sql("请填写当前数据库的名称。")
        require_schema(selected, tail[1])


@dataclass
class Clause:
    is_query: bool = False
    tables: bool = False
    next_table: bool = False


def check_scope(tokens: list[Token], verb: str, selected: str) -> None:
    contexts = [Clause(verb != "SHOW", verb == "UPDATE", verb in {"INSERT", "UPDATE"})]
    for index, token in enumerate(tokens[1:], 1):
        clause = contexts[-1]
        keyword = token.keyword
        if token == Token("symbol", "("):
            is_group = clause.next_table
            clause.next_table = False
            contexts.append(Clause(is_group, is_group, is_group))
        elif token == Token("symbol", ")"):
            if len(contexts) == 1:
                raise invalid_sql("SQL 的括号未配对。")
            contexts.pop()
        elif keyword == "SELECT":
            clause.is_query = True
            clause.tables = clause.next_table = False
        elif clause.is_query and keyword in {"FROM", "JOIN", "STRAIGHT_JOIN", "TABLE"}:
            clause.tables = clause.next_table = True
        elif clause.is_query and keyword == "USING" and not symbol(tokens, index + 1, "("):
            clause.tables = clause.next_table = True
        elif keyword in TABLE_LIST_END:
            clause.tables = clause.next_table = False
        elif clause.tables and token == Token("symbol", ","):
            clause.next_table = True
        elif clause.next_table and token.identifier and keyword not in EXECUTION_MODIFIERS | {"LATERAL"}:
            check_table(tokens, index, selected)
            clause.next_table = False
        elif token.identifier and symbol(tokens, index + 1, ".") and symbol(tokens, index + 3, "."):
            require_schema(selected, token)
    if len(contexts) != 1:
        raise invalid_sql("SQL 的括号未配对。")


def explain_subject(tokens: list[Token]) -> list[Token]:
    if len(tokens) >= 4 and tokens[1].keyword == "FORMAT" and symbol(tokens, 2, "="):
        return tokens[4:]
    return tokens[1:]


def insert_table_index(tokens: list[Token]) -> int:
    index = 1
    while index < len(tokens) and tokens[index].keyword in EXECUTION_MODIFIERS:
        index += 1
    return index + 2 if symbol(tokens, index + 1, ".") else index


def validate_sql(sql: str, selected: str, *, read_only: bool, sql_mode: str = "") -> str:
    tokens = tokenize(sql, sql_mode)
    verb = tokens[0].keyword
    if verb not in READ_VERBS | WRITE_VERBS:
        raise invalid_sql("仅支持 SELECT、SHOW、DESCRIBE、EXPLAIN 和单条 INSERT、UPDATE、DELETE。")
    if read_only and verb in WRITE_VERBS:
        raise ApiError(422, "PROJECT_SQL_READ_ONLY", "只读模式下无法修改数据。")
    subject = explain_subject(tokens) if verb in {"EXPLAIN", "DESCRIBE", "DESC"} else tokens
    command = subject[0].keyword if subject else ""
    allowed_table_call = len(tokens) - len(subject) + insert_table_index(subject) if command == "INSERT" else -1
    for index, token in enumerate(tokens):
        if token.keyword in BLOCKED_WORDS or (token.keyword == "CREATE" and verb != "SHOW"):
            raise invalid_sql("SQL 含有禁止执行的操作。")
        if token.identifier and symbol(tokens, index + 1, "("):
            if (
                token.value.upper() in BLOCKED_WORDS
                or (index > 0 and symbol(tokens, index - 1, ".") and index != allowed_table_call)
            ):
                raise invalid_sql("SQL 含有禁止调用的函数。")
        if index and tokens[index - 1].keyword == "FOR" and token.keyword in {"CONNECTION", "UPDATE", "SHARE"}:
            raise invalid_sql("SQL 执行器不允许查看其他连接或锁定数据。")
    if verb == "SHOW":
        check_show(tokens, selected)
        check_scope(tokens, verb, selected)
    elif command in READ_VERBS | WRITE_VERBS:
        check_scope(subject, command, selected)
    else:
        table = subject[1:] if command == "TABLE" else subject
        if not table or not table[0].identifier or command == "FOR":
            raise invalid_sql("请在 EXPLAIN 或 DESCRIBE 中指定 SQL 或当前数据库的表。")
        end = check_table(table, 0, selected)
        remainder = table[end:]
        if len(remainder) > 1 or (remainder and not (remainder[0].identifier or remainder[0].kind == "string")):
            raise invalid_sql("请在 EXPLAIN 或 DESCRIBE 中指定 SQL 或当前数据库的表。")
    return verb
