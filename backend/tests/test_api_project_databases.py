from base64 import b64encode
from dataclasses import replace
from io import BytesIO
from json import dumps
import os
from pathlib import Path
from secrets import token_urlsafe
from shutil import which
import socket
import subprocess
from time import monotonic, sleep
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.fernet import Fernet
import pymysql
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import ApiError
from app import api_database_execution as execution
from app.api_database_console import mysql_identifier, native_script_packets
from app.api_database_knowledge import MAX_CONTEXT_CHARS, KnowledgeContent, build_prompt_schema
from app.api_database_knowledge_import import SOURCE_SECTION_CHARS, KnowledgeSourceInput, prepare_knowledge_source
from app.api_database_sql import validate_sql
from app.api_lab_models import ApiProjectDatabase, ApiProjectDatabaseRun
from app.config import PROJECT_ROOT, get_settings
from app.db import get_engine
from app.security import API_PREFIX, COOKIE_NAME
from test_routes import ORIGIN, login_with, mysql_client


PREFIX = f"{API_PREFIX}/api-tests"
PROJECTS = f"{PREFIX}/collections"
WORD_RELATION = "payment_records.order_ref 对应 orders.id"


def _dictionary_docx(xml_prefix="", extra_text=""):
    body = f"""{xml_prefix}<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
    <w:body><w:p><w:r><w:t>{WORD_RELATION}</w:t></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>orders.status</w:t></w:r></w:p></w:tc>
    <w:tc><w:p><w:r><w:t>支付状态，paid = 已支付</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    <w:p><w:r><w:t>password=synthetic-document-credential</w:t></w:r></w:p>
    <w:p><w:r><w:t>{extra_text}</w:t></w:r></w:p>
    </w:body></w:document>"""
    file = BytesIO()
    with ZipFile(file, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", body)
    return file.getvalue()


def test_knowledge_source_reads_word_tables_safely_and_splits_long_text():
    scope = {"scope_key": "a" * 64}
    parsed = prepare_knowledge_source(KnowledgeSourceInput(
        **scope, docx_base64=b64encode(_dictionary_docx()).decode("ascii"),
    ))
    assert len(parsed.sections) == 1
    assert WORD_RELATION in parsed.sections[0]
    assert "orders.status | 支付状态，paid = 已支付" in parsed.sections[0]
    assert "synthetic-document-credential" not in parsed.sections[0]

    paragraphs = [f"表 workflow_{index:03} 业务说明 " + ("业务字段关系。" * 35) for index in range(52)]
    long_source = prepare_knowledge_source(KnowledgeSourceInput(**scope, text="\n".join(paragraphs)))
    assert len(long_source.sections) > 1 and all(len(section) <= SOURCE_SECTION_CHARS for section in long_source.sections)
    assert all(any(paragraph in section for section in long_source.sections) for paragraph in paragraphs)

    with pytest.raises(ApiError) as error:
        prepare_knowledge_source(KnowledgeSourceInput(
            **scope, docx_base64=b64encode(_dictionary_docx('<!DOCTYPE w:document [<!ENTITY ref "blocked">]>')).decode("ascii"),
        ))
    assert error.value.code == "API_AI_DOC_INVALID"


@pytest.mark.parametrize(("sql", "read_only", "mode", "kind"), [
    ("SELECT a.id, COUNT(*) FROM sales.orders AS a JOIN sales.items AS b ON b.id = a.id GROUP BY a.id;", True, "", "SELECT"),
    ("SELECT ';', 'a''b', /* ordinary comment */ 1; -- after the statement", True, "", "SELECT"),
    ('SELECT "o"."id" FROM "sales"."orders" AS "o"', True, "ANSI_QUOTES", "SELECT"),
    (r"SELECT 'a\'; # ordinary comment", True, "NO_BACKSLASH_ESCAPES", "SELECT"),
    ("SELECT EXTRACT(YEAR FROM o.placed_at) FROM orders o", True, "", "SELECT"),
    ("SHOW FULL COLUMNS FROM orders FROM sales", True, "", "SHOW"),
    ("SHOW CREATE TABLE sales.orders", True, "", "SHOW"),
    ("EXPLAIN FORMAT=JSON SELECT * FROM sales.orders", True, "", "EXPLAIN"),
    ("DESC sales.orders", True, "", "DESC"),
    ("INSERT INTO sales.orders (id) VALUES (1)", False, "", "INSERT"),
    ("UPDATE orders SET status = 'ready' WHERE id = 1", False, "", "UPDATE"),
    ("DELETE FROM orders WHERE id = 1", False, "", "DELETE"),
])
def test_validate_supported_sql(sql, read_only, mode, kind):
    assert validate_sql(sql, "sales", read_only=read_only, sql_mode=mode) == kind


@pytest.mark.parametrize(("sql", "read_only"), [
    ("SELECT 1; SELECT 2", True),
    ("SELECT /*+ NO_RANGE_OPTIMIZATION(orders) */ 1", True),
    ("/*! SELECT 1 */", True),
    ("UPDATE orders SET status = 'ready'", True),
    ("DROP TABLE orders", False),
    ("TRUNCATE TABLE orders", False),
    ("SELECT * FROM archive.orders", True),
    ("SELECT o.id FROM orders o, archive.orders a", True),
    ("SELECT * FROM (orders o JOIN archive.orders a ON o.id = a.id)", True),
    ("SELECT (SELECT COUNT(*) FROM archive.orders)", True),
    ("SHOW TABLES FROM archive", True),
    ("SHOW COLUMNS FROM orders FROM archive", True),
    ("EXPLAIN UPDATE archive.orders SET status = 'ready'", True),
    ("INSERT INTO archive.orders (id) VALUES (1)", False),
    ("SELECT * FROM orders FOR UPDATE", True),
])
def test_validate_rejects_statements_outside_console_policy(sql, read_only):
    with pytest.raises(ApiError) as rejected:
        validate_sql(sql, "sales", read_only=read_only)
    assert rejected.value.status == 422


def test_platform_database_target_rejected_with_alias(monkeypatch):
    settings = replace(get_settings(), db_host="127.0.0.1", db_port=3307, db_name="testfusion_ai_test")
    monkeypatch.setattr(execution, "get_settings", lambda: settings)
    addresses = {
        "db-local": [execution.normalize_address("::ffff:127.0.0.1")],
        "127.0.0.1": [execution.normalize_address("127.0.0.1")],
    }
    monkeypatch.setattr(execution, "resolve_host", lambda host, _: addresses[host])
    for name in ("TESTFUSION_AI", "testfusion_ai_test", "testfusion_ai_other"):
        with pytest.raises(ApiError) as rejected:
            execution.validate_target(execution.ProjectDatabaseTarget("db-local", 3307, name))
        assert rejected.value.code == "PROJECT_DB_PLATFORM_TARGET"
    execution.validate_target(execution.ProjectDatabaseTarget("db-local", 3307, "sales"))


def test_external_mysql_timeout_budget_and_error_phase(monkeypatch):
    target = execution.ProjectDatabaseTarget("127.0.0.1", 3306, "business_test")
    credentials = execution.ProjectDatabaseCredentials(target, "test_user", token_urlsafe(24))
    monkeypatch.setattr(execution, "validate_target", lambda *_args, **_kwargs: [execution.normalize_address(target.host)])
    monkeypatch.setattr(execution, "monotonic", lambda: 1.0)
    options = {}

    def timeout(**kwargs):
        options.update(kwargs)
        raise TimeoutError

    monkeypatch.setattr(execution.pymysql, "connect", timeout)
    with pytest.raises(ApiError) as error, execution.external_connection(credentials):
        pass
    assert error.value.status == 504 and error.value.code == "PROJECT_DB_TIMEOUT"
    assert "连接外部 MySQL" in error.value.message
    assert (options["connect_timeout"], options["read_timeout"], options["write_timeout"]) == (15, 30, 30)
    assert "等待外部 MySQL 响应" in execution.external_database_error(TimeoutError(), credentials).message


def _databases(project, database_id=None):
    root = f"{PREFIX}/projects/{project}/databases"
    return root if database_id is None else f"{root}/{database_id}"


def _create_project(client, headers, name):
    response = client.post(PROJECTS, headers=headers, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_native_script_preserves_server_grammar_and_client_delimiters():
    basic = "SET @n = 2; SELECT @n, 'a;b'; SHOW DATABASES;"
    assert list(native_script_packets(basic)) == [basic]
    raw = "\n".join((
        "SELECT 'DELIMITER $$';", "/*", "DELIMITER /", "*/", "DELIMITER $$",
        "CREATE PROCEDURE demo() BEGIN SELECT '$$'; SELECT 2; END$$",
        "DELIMITER ;", "CALL demo(); SELECT 3;",
    ))
    assert list(native_script_packets(raw)) == [
        "SELECT 'DELIMITER $$';\n/*\nDELIMITER /\n*/",
        "CREATE PROCEDURE demo() BEGIN SELECT '$$'; SELECT 2; END",
        "CALL demo(); SELECT 3;",
    ]


def test_sql_knowledge_selection_keeps_relevant_tables_and_join_columns():
    def table(name, *fields):
        return {"name": name, "columns": [
            {"name": field, "type": "int", "key": "", "nullable": False} for field in fields
        ]}

    catalog = {
        "tables": [
            *[table(f"aaa_log_{index}", "id") for index in range(25)],
            table("orders", *[f"f{index}" for index in range(500)], "customer_ref", "paid_amount"),
            table("members", "member_no"), table("addresses", "member_fk"),
        ],
        "foreign_keys": [{
            "from_table": "addresses", "to_table": "members", "source": "foreign_key", "name": "member_fk",
            "columns": [{"from_column": "member_fk", "to_column": "member_no"}],
        }],
    }
    knowledge = KnowledgeContent.model_validate({
        "table_notes": [{
            "name": "orders", "aliases": ["订单流水"], "fields": [
                {"name": "paid_amount", "description": "实付金额", "unit": "分"},
                {"name": "removed_field", "description": "旧字段"},
            ],
        }],
        "relations": [
            {"from_table": "orders", "to_table": "members", "description": "交易归属核对", "columns": [
                {"from_column": "customer_ref", "to_column": "member_no"},
            ]},
            {"from_table": "orders", "to_table": "members", "columns": [
                {"from_column": "removed_field", "to_column": "member_no"},
            ]},
        ],
    })
    context = build_prompt_schema(catalog, knowledge, "按订单流水查询实付金额", None)
    assert [table["name"] for table in context.tables[:3]] == ["orders", "members", "addresses"]
    fields = {field["name"]: field for field in context.tables[0]["columns"]}
    assert {"customer_ref", "paid_amount"} <= fields.keys() and fields["paid_amount"]["unit"] == "分"
    assert "removed_field" not in fields
    assert {relation["source"] for relation in context.relations} == {"foreign_key", "manual"}
    assert context.reference().limited is True
    relation_match = build_prompt_schema(catalog, knowledge, "交易归属核对", None)
    assert {table["name"] for table in relation_match.tables[:2]} == {"orders", "members"}


def test_sql_knowledge_keeps_a_long_join_path_in_a_large_catalog():
    def column(name, key=""):
        return {"name": name, "type": "bigint", "nullable": False, "key": key}

    chain = ["orders", *[f"workflow_{index:02}" for index in range(16)], "settlements"]
    core_tables = [{"name": name, "columns": [column("id", "PRI"), column("parent_ref"), column("tenant_id")]}
                   for name in chain]
    joins = [{
        "from_table": child, "to_table": parent, "source": "foreign_key", "name": f"fk_{child}",
        "columns": [{"from_column": "parent_ref", "to_column": "id"}, {"from_column": "tenant_id", "to_column": "tenant_id"}],
    } for parent, child in zip(chain, chain[1:])]

    full = build_prompt_schema({"tables": core_tables, "foreign_keys": joins}, KnowledgeContent(), "核对 orders 和 settlements", None)
    assert len(full.tables) == 18 and len(full.relations) == 17 and not full.limited

    auxiliary = [f"aaa_log_{index:03}" for index in range(300)]
    noisy_catalog = {
        "tables": [*core_tables, *[{
            "name": name, "comment": "orders settlements 核对日志", "columns": [column("id", "PRI"), column("parent_ref")],
        } for name in auxiliary]],
        "foreign_keys": [*[
            {"from_table": name, "to_table": "orders", "source": "foreign_key", "name": f"fk_{name}",
             "columns": [{"from_column": "parent_ref", "to_column": "id"}]}
            for name in auxiliary
        ], *joins],
    }
    context = build_prompt_schema(noisy_catalog, KnowledgeContent(), "核对 orders 和 settlements", None)
    assert {table["name"] for table in context.tables[:18]} == set(chain)
    assert {relation["name"] for relation in joins} <= {relation["name"] for relation in context.relations}
    supplied = {table["name"]: {field["name"] for field in table["columns"]} for table in context.tables}
    for relation in context.relations:
        assert {col["from_column"] for col in relation["columns"]} <= supplied[relation["from_table"]]
        assert {col["to_column"] for col in relation["columns"]} <= supplied[relation["to_table"]]
    assert len(dumps({"tables": context.tables, "relations": context.relations}, ensure_ascii=False)) <= MAX_CONTEXT_CHARS
    assert context.limited and context.reference().total_tables == 318


@pytest.fixture(scope="session")
def console_mysql_server(tmp_path_factory):
    if os.getenv("TF_TEST_NATIVE_MYSQL") != "1":
        pytest.skip("Set TF_TEST_NATIVE_MYSQL=1 to launch a temporary separate MySQL instance")
    executable = which("mysqld")
    if executable is None:
        pytest.skip("A local mysqld executable is required for native SQL integration tests")
    directory = tmp_path_factory.mktemp("tf-console-mysql")
    data = directory / "data"
    password = token_urlsafe(24)
    init = directory / "initialize-root.sql"
    init.write_text(f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{password}';\n", encoding="ascii")
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    server_log = directory / "server.log"
    arguments = [
        executable, "--no-defaults", f"--basedir={Path(executable).parent.parent}", f"--datadir={data}",
        f"--log-error={server_log}", "--innodb-buffer-pool-size=64M", "--skip-log-bin", "--mysqlx=OFF",
    ]
    if os.name == "nt":
        arguments.insert(2, "--no-monitor")
    creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    initialized = subprocess.run([*arguments, "--initialize-insecure"], timeout=55, creationflags=creation)
    assert initialized.returncode == 0, f"Temporary MySQL initialization failed. See {server_log}"
    process = subprocess.Popen([
        *arguments, "--bind-address=127.0.0.1", f"--port={port}", f"--init-file={init}",
        f"--pid-file={directory / 'mysql.pid'}", "--local-infile=OFF", "--secure-file-priv=NULL",
    ], creationflags=creation, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    root = {"host": "127.0.0.1", "port": port, "user": "root", "password": password, "autocommit": True}
    try:
        deadline = monotonic() + 30
        while process.poll() is None and monotonic() < deadline:
            try:
                connection = pymysql.connect(**root, connect_timeout=1)
            except pymysql.MySQLError:
                sleep(0.2)
            else:
                connection.close()
                break
        else:
            pytest.fail(f"Temporary MySQL failed to start. See {server_log}")
        init.unlink(missing_ok=True)
        yield root
    finally:
        init.unlink(missing_ok=True)
        if process.poll() is None:
            try:
                connection = pymysql.connect(**root, connect_timeout=2, read_timeout=3)
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("SHUTDOWN")
                finally:
                    connection.close()
                process.wait(timeout=8)
            except (pymysql.MySQLError, OSError, subprocess.TimeoutExpired):
                process.terminate()
                process.wait(timeout=8)


@pytest.fixture
def console_database(console_mysql_server):
    root = console_mysql_server
    suffix = uuid4().hex[:12]
    name = "tf_console_" + suffix
    username = "tf_sql_" + suffix
    password = token_urlsafe(24)
    schema = mysql_identifier(name)
    grants = mysql_identifier(name.replace("_", "\\_"))
    admin = pymysql.connect(**root)
    try:
        with admin.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE {schema} CHARACTER SET utf8mb4")
            cursor.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s", (username, password))
            cursor.execute(f"GRANT ALL ON {grants}.* TO %s@'127.0.0.1'", (username,))
            cursor.execute(f"CREATE TABLE {schema}.orders (id INT PRIMARY KEY, status VARCHAR(20), amount DECIMAL(10,2))")
            cursor.executemany(
                f"INSERT INTO {schema}.orders VALUES (%s, %s, %s)",
                [(number, "paid" if number % 2 else "pending", "12.50") for number in range(1, 62)],
            )
        yield {"host": root["host"], "port": root["port"], "database_name": name, "username": username, "password": password}
    finally:
        try:
            with admin.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS {schema}")
                cursor.execute("DROP USER IF EXISTS %s@'127.0.0.1'", (username,))
        finally:
            admin.close()


@pytest.fixture
def external_mysql(mysql_client):
    settings = get_settings()
    option_file = PROJECT_ROOT / "storage" / "phase1" / "mysql-root.cnf"
    if settings.db_port != 3307 or not Path(option_file).is_file():
        pytest.skip("External integration fixtures require the isolated local TestFusion MySQL instance")
    host, port = settings.db_host, settings.db_port
    name = "tf_ext_fixture_" + uuid4().hex[:12]
    sample_password = token_urlsafe(24)
    users = [(f"{name}_{label}", f"{name}_{label}") for label in ("a", "b")]
    connection = pymysql.connect(
        host=host, port=port, read_default_file=str(option_file), autocommit=True,
        connect_timeout=5, read_timeout=10, write_timeout=10,
    )
    try:
        with connection.cursor() as cursor:
            for database, user in users:
                cursor.execute(f"CREATE DATABASE {database} CHARACTER SET utf8mb4")
                cursor.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s", (user, sample_password))
                cursor.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {database}.* TO %s@'127.0.0.1'", (user,))
                cursor.execute(f"CREATE TABLE {database}.orders (id INT PRIMARY KEY, amount DECIMAL(10,2), placed DATE, blob_value BLOB)")
                cursor.executemany(
                    f"INSERT INTO {database}.orders VALUES (%s, %s, %s, %s)",
                    [(i, "9.99", "2026-12-03", b"\x01\xff") for i in range(1, 204)],
                )
            cursor.execute("SELECT VERSION()")
            version = cursor.fetchone()[0]
        yield [
            {"host": host, "port": port, "database_name": database, "username": user, "password": sample_password}
            for database, user in users
        ], version
    finally:
        try:
            with connection.cursor() as cursor:
                for database, user in users:
                    cursor.execute(f"DROP DATABASE IF EXISTS {database}")
                    cursor.execute("DROP USER IF EXISTS %s@'127.0.0.1'", (user,))
        finally:
            connection.close()


@pytest.mark.mysql
def test_project_databases_crud_scoping_query_and_failure_isolation(mysql_client, external_mysql, monkeypatch):
    client, new_data = mysql_client
    connections, version = external_mysql
    monkeypatch.setenv("AI_CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    details = new_data("owner")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    assert login.status_code == 200
    owner_id = login.json()["id"]
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    project_a = _create_project(client, headers, "项目 A")
    project_b = _create_project(client, headers, "项目 B")

    form_a, form_b = (dict(item, name="订单测试库") for item in connections)
    forbidden = {**form_a, "database_name": get_settings().db_name}
    assert client.post(_databases(project_a), json=form_a).status_code == 403
    assert client.post(_databases(project_a), headers=headers, json=forbidden).json()["code"] == "PROJECT_DB_PLATFORM_TARGET"
    forbidden.pop("name")
    assert client.post(_databases(project_a) + "/test", headers=headers, json=forbidden).json()["code"] == "PROJECT_DB_PLATFORM_TARGET"
    server_only = {key: value for key, value in connections[0].items() if key != "database_name"}
    probe = client.post(_databases(project_a) + "/test", headers=headers, json=server_only)
    assert probe.json() == {"connected": True, "version": version}
    assert client.get(_databases(project_a)).json() == []
    draft = client.post(_databases(project_a) + "/test", headers=headers, json=connections[0])
    assert draft.json() == {"connected": True, "version": version}

    response_a = client.post(_databases(project_a), headers=headers, json=form_a)
    response_b = client.post(_databases(project_b), headers=headers, json=form_b)
    assert response_a.status_code == response_b.status_code == 201
    a, b = response_a.json(), response_b.json()
    secondary = client.post(_databases(project_a), headers=headers, json={**form_a, "name": "备用连接"})
    assert secondary.status_code == 201
    assert a["has_password"] and "encrypted_password" not in a and "password" not in a
    assert client.post(_databases(project_a), headers=headers, json=form_a).status_code == 409
    with Session(get_engine()) as db:
        stored = db.get(ApiProjectDatabase, a["id"])
        encrypted = stored.encrypted_password
        assert stored.owner_id == owner_id and form_a["password"] not in encrypted

    update = client.put(_databases(project_a, a["id"]), headers=headers, json={**form_a, "password": "", "description": "改备注"})
    assert update.status_code == 200 and update.json()["description"] == "改备注"
    with Session(get_engine()) as db:
        assert db.get(ApiProjectDatabase, a["id"]).encrypted_password == encrypted
    saved = client.post(_databases(project_a) + "/test", headers=headers, json={"db_id": a["id"]})
    assert saved.json()["version"] == version
    assert {item["id"] for item in client.get(_databases(project_a)).json()} == {a["id"], secondary.json()["id"]}
    assert [item["id"] for item in client.get(_databases(project_b)).json()] == [b["id"]]
    assert client.post(_databases(project_a) + "/test", headers=headers, json={"db_id": b["id"]}).status_code == 404
    cross_project = _databases(project_a, b["id"])
    assert client.get(cross_project + "/tables").status_code == 404
    assert client.post(cross_project + "/query", headers=headers, json={"sql": "SELECT 1"}).status_code == 404
    assert client.put(cross_project, headers=headers, json=form_a).status_code == 404
    assert client.delete(cross_project, headers=headers).status_code == 404

    base = _databases(project_a, a["id"])
    table_response = client.get(base + "/tables")
    assert table_response.status_code == 200, table_response.text
    assert {column["name"] for column in table_response.json()[0]["columns"]} == {"id", "amount", "placed", "blob_value"}
    reply = client.post(base + "/query", headers=headers, json={"sql": "SELECT * FROM orders ORDER BY id"})
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert result["columns"] == ["id", "amount", "placed", "blob_value"]
    assert result["rows"][0] == [1, "9.99", "2026-12-03", "0x01ff"]
    assert result["row_count"] == len(result["rows"]) == 200 and result["truncated"] is True
    change = "UPDATE orders SET amount = 19.99 WHERE id = 1"
    locked = client.post(base + "/query", headers=headers, json={"sql": change})
    assert locked.json()["code"] == "PROJECT_SQL_READ_ONLY"
    changed = client.post(base + "/query", headers=headers, json={"sql": change, "read_only": False})
    assert changed.status_code == 200 and changed.json()["affected_rows"] == 1
    for target, expected in ((base, "19.99"), (_databases(project_b, b["id"]), "9.99")):
        query = client.post(target + "/query", headers=headers, json={"sql": "SELECT amount FROM orders WHERE id = 1"})
        assert query.json()["rows"] == [[expected]]
    invalid = client.post(base + "/query", headers=headers, json={"sql": "SELECT FROM orders"})
    assert invalid.json()["code"] == "PROJECT_DB_SQL_ERROR"

    wrong_password = token_urlsafe(24)
    failure = client.post(_databases(project_a) + "/test", headers=headers, json={**connections[0], "password": wrong_password})
    assert failure.json()["code"] == "PROJECT_DB_ACCESS_DENIED" and wrong_password not in failure.text
    with socket.socket() as server_down:
        server_down.bind(("127.0.0.1", 0))
        unavailable = client.post(_databases(project_a) + "/test", headers=headers, json={
            **connections[0], "port": server_down.getsockname()[1],
        })
        assert unavailable.json()["code"] == "PROJECT_DB_UNREACHABLE"
    assert client.get(f"{API_PREFIX}/health/ready").status_code == 200
    case = client.post(PREFIX + "/cases", headers=headers, json={
        "name": "外部库异常后保存接口", "collection_id": project_a,
        "request": {"target_id": "unconfigured", "method": "GET", "path": "/health"},
    })
    assert case.status_code == 201, case.text

    outsider = new_data("outsider")
    assert client.post(f"{API_PREFIX}/auth/register", json=outsider).status_code == 201
    other = login_with(client, outsider)
    assert other.status_code == 200
    other_headers = {"X-CSRF-Token": other.json()["csrf_token"]}
    assert client.get(_databases(project_a)).status_code == 404
    assert client.post(base + "/query", headers=other_headers, json={"sql": "SELECT 1"}).status_code == 404
    assert client.post(_databases(project_a) + "/test", headers=other_headers, json={"db_id": a["id"]}).status_code == 404
    assert client.post(f"{API_PREFIX}/auth/logout", headers=other_headers).status_code == 204
    login = login_with(client, details)
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    assert client.delete(f"{PROJECTS}/{project_a}", headers=headers).status_code == 204
    assert client.delete(_databases(project_b, b["id"]), headers=headers).status_code == 204
    with Session(get_engine()) as db:
        assert db.scalars(select(ApiProjectDatabase.id).where(ApiProjectDatabase.owner_id == owner_id)).all() == []


@pytest.mark.mysql
def test_native_script_tables_history_ai_and_platform_boundary(mysql_client, console_database, monkeypatch):
    client, new_data = mysql_client
    monkeypatch.setenv("AI_CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    details = new_data("native")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    project = _create_project(client, headers, "原生 SQL")
    other_project = _create_project(client, headers, "隔离项目")
    response = client.post(_databases(project), headers=headers, json={**console_database, "name": "业务库"})
    assert response.status_code == 201, response.text
    db_id = response.json()["id"]
    base = _databases(project, db_id)

    first_page = client.get(base + "/tables/data", params={"table": "orders", "page_size": 2}).json()
    assert first_page["rows"] == [[1, "paid", "12.50"], [2, "pending", "12.50"]] and first_page["has_more"]
    filtered = client.get(base + "/tables/data", params={"table": "orders", "column": "status", "keyword": "pend", "page": 2, "page_size": 1})
    assert filtered.json()["rows"] == [[4, "pending", "12.50"]]
    assert client.get(base + "/tables/data", params={"table": "orders", "keyword": "%"}).json()["rows"] == []

    script = (
        "CREATE TABLE sample (id INT PRIMARY KEY); INSERT INTO sample VALUES (7); "
        "WITH chosen AS (SELECT id FROM sample) SELECT id FROM chosen; SHOW COLUMNS FROM sample;"
    )
    result = client.post(base + "/sql-runs", headers=headers, json={"sql": script})
    assert result.status_code == 200, result.text
    batch = result.json()
    assert batch["status"] == "finished" and len(batch["messages"]) == 4
    assert batch["results"][0]["rows"] == [[7]]
    assert batch["results"][1]["rows"][0][0] == "id"
    assert len(client.get(base + "/sql-runs").json()) == 1
    history = client.get(base + f"/sql-runs/{batch['history_id']}").json()
    assert history["sql"] == script and history["results"] == batch["results"]
    with Session(get_engine()) as db:
        stored = db.get(ApiProjectDatabaseRun, batch["history_id"])
        assert script.encode() not in stored.encrypted_snapshot
    assert client.get(_databases(other_project, db_id) + f"/sql-runs/{batch['history_id']}").status_code == 404

    transaction = client.post(base + "/sql-runs", headers=headers, json={
        "sql": "START TRANSACTION; UPDATE sample SET id = 8; ROLLBACK; SELECT id FROM sample;", "mode": "selection",
    }).json()
    assert transaction["results"][0]["rows"] == [[7]]
    routine = client.post(base + "/sql-runs", headers=headers, json={
        "sql": "DELIMITER $$\nCREATE PROCEDURE demo() BEGIN SELECT 'a;b'; SELECT 2; END$$\nDELIMITER ;\nCALL demo();",
    }).json()
    assert routine["status"] == "finished" and [item["rows"] for item in routine["results"]] == [[["a;b"]], [[2]]]
    failure = client.post(base + "/sql-runs", headers=headers, json={
        "sql": "SELECT 1; SELECT * FROM unavailable_table; SELECT 2;",
    }).json()
    assert failure["status"] == "error" and len(failure["results"]) == 1
    assert "MySQL" in failure["messages"][-1]["text"]

    model = client.post(f"{API_PREFIX}/ai/model-configs", headers=headers, json={
        "name": "测试模型", "provider": "openai", "model_id": "synthetic", "api_key": token_urlsafe(24),
    })
    assert model.status_code == 201, model.text
    captured = {}

    async def fake_chat(credential, prompt, payload, **kwargs):
        captured.update(payload)
        return {"sql": "SELECT COUNT(*) FROM orders;", "summary": "订单总数"}

    monkeypatch.setattr("app.api_ai_drafts.bounded_chat_json", fake_chat)
    draft = client.post(base + "/ai-sql", headers=headers, json={
        "model_config_id": model.json()["id"], "description": "统计订单总数", "table": "orders",
    })
    assert draft.json()["sql"] == "SELECT COUNT(*) FROM orders;" and draft.json()["summary"] == "订单总数"
    assert "orders" in draft.json()["context"]["tables"]
    assert captured["tables"][0]["name"] == "orders"
    assert set(captured["tables"][0]["columns"][0]) == {"name", "type", "nullable", "key"}
    assert console_database["password"] not in str(captured) and "12.50" not in str(captured)
    assert len(client.get(base + "/sql-runs").json()) == 4

    shared = client.post(_databases(project), headers=headers, json={
        **console_database, "name": "平台同实例", "port": get_settings().db_port,
    }).json()
    blocked = client.post(_databases(project, shared["id"]) + "/sql-runs", headers=headers, json={"sql": "SELECT 1"})
    assert blocked.status_code == 403 and blocked.json()["code"] == "PROJECT_DB_PLATFORM_INSTANCE"
    assert client.get(f"{API_PREFIX}/health/ready").status_code == 200


@pytest.mark.mysql
def test_sql_knowledge_sync_persistence_scope_and_prompt(mysql_client, console_database, monkeypatch):
    client, new_data = mysql_client
    monkeypatch.setenv("AI_CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    details = new_data("knowledge")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    project = _create_project(client, headers, "SQL 知识库")
    other_project = _create_project(client, headers, "其他项目")
    db_id = client.post(_databases(project), headers=headers, json={**console_database, "name": "业务库"}).json()["id"]
    base = _databases(project, db_id)
    with pymysql.connect(
        host=console_database["host"], port=console_database["port"], database=console_database["database_name"],
        user=console_database["username"], password=console_database["password"], charset="utf8mb4",
    ) as connection, connection.cursor() as cursor:
        cursor.execute("ALTER TABLE orders ADD member_ref INT COMMENT '购买人编号'")
        cursor.execute("CREATE TABLE members (member_no INT PRIMARY KEY) COMMENT='会员基础信息'")
        cursor.execute("CREATE TABLE order_lines (order_id INT, CONSTRAINT parent_order FOREIGN KEY (order_id) REFERENCES orders(id))")

    catalog = client.get(base + "/knowledge/schema")
    assert catalog.status_code == 200, catalog.text
    schema = catalog.json()
    tables = {table["name"]: table for table in schema["tables"]}
    assert tables["members"]["comment"] == "会员基础信息"
    assert next(field for field in tables["orders"]["columns"] if field["name"] == "member_ref")["comment"] == "购买人编号"
    assert schema["foreign_keys"] == [{
        "from_table": "order_lines", "to_table": "orders", "name": "parent_order", "source": "foreign_key",
        "columns": [{"from_column": "order_id", "to_column": "id"}],
    }]

    empty = client.get(base + "/knowledge").json()
    assert empty["revision"] == 0 and not empty["table_notes"]
    content = {
        **empty,
        "table_notes": [{
            "name": "orders", "description": "保存订单的交易状态", "aliases": ["订单流水"],
            "fields": [
                {"name": "status", "description": "交易状态", "values": "paid = 已支付"},
                {"name": "amount", "description": "实付金额", "unit": "元"},
            ],
        }],
        "relations": [{
            "from_table": "orders", "to_table": "members", "cardinality": "many_to_one", "description": "订单对应会员",
            "columns": [{"from_column": "member_ref", "to_column": "member_no"}],
        }],
    }
    assert client.put(base + "/knowledge", json=content).status_code == 403
    raised = client.put(base + "/knowledge", headers=headers, json=content)
    assert raised.status_code == 200, raised.text
    saved = raised.json()
    assert saved["revision"] == 1 and client.get(base + "/knowledge").json() == saved
    assert client.put(base + "/knowledge", headers=headers, json=content).status_code == 409
    assert client.get(_databases(other_project, db_id) + "/knowledge").status_code == 404
    assert client.get(_databases(other_project, db_id) + "/knowledge/schema").status_code == 404
    different_id = client.post(_databases(project), headers=headers, json={**console_database, "name": "另一连接"}).json()["id"]
    assert client.get(_databases(project, different_id) + "/knowledge").json()["table_notes"] == []

    model = client.post(f"{API_PREFIX}/ai/model-configs", headers=headers, json={
        "name": "知识库验收模型", "provider": "openai", "model_id": "synthetic", "api_key": token_urlsafe(24),
    })
    assert model.status_code == 201, model.text
    captured = {}

    async def fake_chat(credential, prompt, payload, **kwargs):
        captured.update(payload)
        return {"sql": "SELECT o.amount FROM orders o JOIN members m ON o.member_ref = m.member_no WHERE o.status = 'paid';"}

    monkeypatch.setattr("app.api_ai_drafts.bounded_chat_json", fake_chat)
    draft = client.post(base + "/ai-sql", headers=headers, json={
        "model_config_id": model.json()["id"], "description": "查订单流水关联的会员和实付金额",
    })
    assert draft.status_code == 200, draft.text
    fields = {field["name"]: field for field in captured["tables"][0]["columns"]}
    assert captured["tables"][0]["name"] == "orders" and captured["tables"][0]["aliases"] == ["订单流水"]
    assert fields["status"]["values"] == "paid = 已支付" and fields["amount"]["unit"] == "元"
    assert {relation["source"] for relation in draft.json()["context"]["relations"]} == {"manual", "foreign_key"}
    assert draft.json()["context"]["total_tables"] == 3
    assert console_database["password"] not in str(captured) and "12.50" not in str(captured)

    alternate_schema = {**console_database, "database_name": "another_schema", "name": "业务库"}
    assert client.put(base, headers=headers, json=alternate_schema).status_code == 200
    assert client.get(base + "/knowledge").json()["revision"] == 0
    assert client.put(base + "/knowledge", headers=headers, json=saved).status_code == 409
    assert client.put(base, headers=headers, json={**console_database, "name": "业务库"}).status_code == 200
    assert client.get(base + "/knowledge").json() == saved

    peer = new_data("knowledge-peer")
    assert client.post(f"{API_PREFIX}/auth/register", json=peer).status_code == 201
    peer_login = login_with(client, peer)
    assert peer_login.status_code == 200
    peer_headers = {"Origin": ORIGIN, "X-CSRF-Token": peer_login.json()["csrf_token"]}
    assert client.get(base + "/knowledge").status_code == 404
    assert client.get(base + "/knowledge/schema").status_code == 404
    assert client.put(base + "/knowledge", headers=peer_headers, json=saved).status_code == 404


@pytest.mark.mysql
def test_knowledge_document_import_checks_live_schema_and_permissions(mysql_client, console_database, monkeypatch):
    client, new_data = mysql_client
    monkeypatch.setenv("AI_CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    details = new_data("knowledge-doc")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    assert login.status_code == 200
    headers = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}
    project = _create_project(client, headers, "数据字典导入")
    other_project = _create_project(client, headers, "另一个项目")
    saved_connection = client.post(_databases(project), headers=headers, json={**console_database, "name": "文档验收库"})
    assert saved_connection.status_code == 201, saved_connection.text
    database = saved_connection.json()["id"]
    base = _databases(project, database) + "/knowledge"
    other = _databases(other_project, database) + "/knowledge/import"
    original = client.get(base).json()

    with pymysql.connect(
        host=console_database["host"], port=console_database["port"], database=console_database["database_name"],
        user=console_database["username"], password=console_database["password"], charset="utf8mb4",
    ) as connection, connection.cursor() as cursor:
        cursor.execute("CREATE TABLE payment_records (order_ref INT, invoice_ref INT) COMMENT='支付流水'")

    source = {"scope_key": original["scope_key"], "docx_base64": b64encode(_dictionary_docx()).decode("ascii")}
    source_path = base + "/import/source"
    preview_path = base + "/import/preview"
    assert client.post(source_path, json=source).status_code == 403
    assert client.post(other + "/source", headers=headers, json=source).status_code == 404
    assert client.post(source_path, headers=headers, json={**source, "scope_key": "0" * 64}).status_code == 409
    assert client.post(source_path, headers=headers, json={**source, "docx_base64": "a" * (2 * 1024 * 1024 + 1024)}).status_code == 413
    parsed = client.post(source_path, headers=headers, json=source)
    assert parsed.status_code == 200, parsed.text
    section = parsed.json()["sections"][0]

    model = client.post(f"{API_PREFIX}/ai/model-configs", headers=headers, json={
        "name": "文档验收模型", "provider": "openai", "model_id": "synthetic", "api_key": token_urlsafe(24),
    })
    assert model.status_code == 201, model.text
    mapping = {
        "from_table": "PAYMENT_RECORDS", "to_table": "orders", "cardinality": "many_to_one",
        "columns": [{"from_column": "order_ref", "to_column": "ID"}], "evidence": WORD_RELATION,
        "description": "支付流水归属订单",
    }
    captured = {}

    async def fake_chat(credential, prompt, payload, **kwargs):
        captured.update(payload)
        return {"table_notes": [
            {"name": "ORDERS", "aliases": ["订单"], "fields": [
                {"name": "STATUS", "description": "支付状态", "values": "paid = 已支付"},
                {"name": "missing_field", "description": "无法映射的字段"},
            ]},
            {"name": "removed_table", "description": "旧版文档的表"},
        ], "relations": [
            mapping,
            {**mapping, "columns": [{"from_column": "missing_ref", "to_column": "id"}]},
            {**mapping, "columns": [{"from_column": "invoice_ref", "to_column": "id"}], "evidence": "并不存在的证据片段"},
        ], "unmatched": ["账单状态的其他取值需要确认"]}

    monkeypatch.setattr("app.api_ai_drafts.bounded_chat_json", fake_chat)
    document = {"scope_key": original["scope_key"], "model_config_id": model.json()["id"], "section": section}
    assert client.post(preview_path, json=document).status_code == 403
    assert client.post(other + "/preview", headers=headers, json=document).status_code == 404
    assert client.post(preview_path, headers=headers, json={**document, "scope_key": "0" * 64}).status_code == 409
    assert not captured
    result = client.post(preview_path, headers=headers, json=document)
    assert result.status_code == 200, result.text
    preview = result.json()
    assert [(row["name"], [field["name"] for field in row["fields"]]) for row in preview["table_notes"]] == [("orders", ["status"])]
    assert len(preview["relations"]) == 1
    relation = preview["relations"][0]
    assert relation["from_table"] == "payment_records" and relation["source"] == "document" and relation["evidence"] == WORD_RELATION
    assert relation["columns"] == [{"from_column": "order_ref", "to_column": "id"}]
    assert any("missing_field" in item for item in preview["unmatched"])
    assert any("removed_table" in item for item in preview["unmatched"])
    assert any("原文依据" in item for item in preview["unmatched"])
    assert any("连接字段缺失" in item for item in preview["unmatched"])
    assert {entry["name"] for entry in captured["schema"]["tables"]} == {"orders", "payment_records"}
    assert "synthetic-document-credential" not in str(captured) and console_database["password"] not in str(captured)
    assert client.get(base).json() == original

    saved = client.put(base, headers=headers, json={
        **original, "table_notes": preview["table_notes"],
        "relations": [{key: value for key, value in relation.items() if key not in {"source", "evidence"}}],
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1 and client.get(base).json() == saved.json()

    peer = new_data("doc-peer")
    assert client.post(f"{API_PREFIX}/auth/register", json=peer).status_code == 201
    peer_login = login_with(client, peer)
    assert peer_login.status_code == 200
    peer_headers = {"Origin": ORIGIN, "X-CSRF-Token": peer_login.json()["csrf_token"]}
    assert client.post(source_path, headers=peer_headers, json=source).status_code == 404
    assert client.post(preview_path, headers=peer_headers, json=document).status_code == 404


@pytest.mark.mysql
@pytest.mark.skipif(os.getenv("TF_TEST_PROJECT_DATABASE_BROWSER") != "1", reason="Opt in to Chrome on the running test profile")
def test_project_sql_browser(mysql_client, console_database):
    playwright_api = pytest.importorskip("playwright.sync_api")
    runtime = PROJECT_ROOT / "storage" / "phase1"
    if (runtime / "active-profile.txt").read_text(encoding="utf-8").strip() != "test":
        pytest.fail("Run the project SQL browser test on the isolated test profile")
    client, new_data = mysql_client
    details = new_data("browser")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    assert login.status_code == 200
    headers = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}
    project_name = "浏览器数据库验收"
    _create_project(client, headers, project_name)
    target = console_database
    with pymysql.connect(
        host=target["host"], port=target["port"], database=target["database_name"],
        user=target["username"], password=target["password"], charset="utf8mb4",
    ) as connection, connection.cursor() as cursor:
        cursor.execute("CREATE TABLE payment_records (order_ref INT) COMMENT='支付记录'")

    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=[
            "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.context.add_cookies([{"name": COOKIE_NAME, "value": client.cookies.get(COOKIE_NAME), "url": ORIGIN}])
            page.goto(ORIGIN + "/api-tests")
            page.get_by_role("button", name="添加到 " + project_name).click()
            playwright_api.expect(page.get_by_role("button", name="新建功能模块")).to_be_visible()
            page.get_by_role("button", name="SQL 执行器", exact=True).click()
            playwright_api.expect(page.get_by_role("navigation", name="主导航")).to_be_visible()
            window = page.get_by_role("dialog", name="SQL 执行器")
            playwright_api.expect(window.get_by_text("当前项目还没有数据库连接。保存连接后即可查看表并执行 SQL。")).to_be_visible()
            page.get_by_role("button", name="配置数据库", exact=True).click()
            dialog = page.get_by_role("dialog", name="配置数据库")
            dialog.get_by_role("button", name="新增连接").click()
            for label, value in (
                ("连接名称", "订单测试库"), ("主机地址", target["host"]), ("端口", str(target["port"])),
                ("用户名", target["username"]), ("密码", target["password"]),
            ):
                dialog.get_by_label(label, exact=True).fill(value)
            host_field = dialog.get_by_label("主机地址", exact=True)
            field_box = host_field.bounding_box()
            dialog_box = dialog.bounding_box()
            assert field_box is not None and dialog_box is not None
            y = field_box["y"] + field_box["height"] / 2
            outside_x = dialog_box["x"] - 8
            page.mouse.move(field_box["x"] + 58, y)
            page.mouse.down()
            page.mouse.move(outside_x, y, steps=8)
            page.mouse.up()
            playwright_api.expect(dialog).to_be_visible()
            page.mouse.click(outside_x, y)
            playwright_api.expect(host_field).to_have_value(target["host"])
            dialog.get_by_role("button", name="测试连接", exact=True).click()
            playwright_api.expect(dialog.get_by_text("服务器连接成功", exact=False)).to_be_visible()
            playwright_api.expect(dialog.get_by_role("button", name="保存连接", exact=True)).to_be_disabled()
            dialog.get_by_label("数据库名", exact=True).fill(target["database_name"])
            dialog.get_by_role("button", name="测试连接", exact=True).click()
            playwright_api.expect(dialog.get_by_text("连接成功", exact=False)).to_be_visible()
            dialog.get_by_role("button", name="保存连接", exact=True).click()
            playwright_api.expect(dialog.get_by_text("数据库连接已保存。")).to_be_visible()
            dialog.get_by_role("button", name="编辑", exact=True).click()
            playwright_api.expect(dialog.get_by_label("密码", exact=True)).to_have_value("")
            dialog.get_by_label("密码", exact=True).fill(token_urlsafe(24))
            dialog.get_by_role("button", name="测试连接", exact=True).last.click()
            playwright_api.expect(dialog.get_by_text("MySQL 拒绝访问", exact=False)).to_be_visible()
            dialog.get_by_role("button", name="关闭配置数据库").click()

            model = page.request.post(ORIGIN + API_PREFIX + "/ai/model-configs", headers=headers, data={
                "name": "浏览器验收模型", "provider": "openai", "model_id": "synthetic", "api_key": token_urlsafe(24),
            })
            assert model.status == 201

            window.get_by_role("button", name="数据库知识库").click()
            knowledge = page.get_by_role("dialog", name="数据库知识库")
            knowledge.get_by_role("button", name="payment_records", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("数据库注释 · 支付记录", exact=True)).to_be_visible()
            knowledge.get_by_role("button", name="orders", exact=True).click()
            knowledge.get_by_role("textbox", name="表说明", exact=True).fill("保存各笔交易订单")
            knowledge.get_by_role("textbox", name="业务别名", exact=True).fill("订单流水")
            knowledge.get_by_text("amount", exact=True).click()
            knowledge.get_by_role("textbox", name="字段说明 amount", exact=True).fill("订单实付金额")
            knowledge.get_by_role("textbox", name="单位 amount", exact=True).fill("元")
            knowledge.get_by_role("button", name="表关系", exact=True).click()
            knowledge.get_by_role("button", name="新增关系", exact=True).click()
            knowledge.get_by_label("目标表", exact=True).select_option("payment_records")
            knowledge.get_by_label("来源字段 1", exact=True).select_option("id")
            knowledge.get_by_label("目标字段 1", exact=True).select_option("order_ref")
            knowledge.get_by_label("关联类型", exact=True).select_option("one_to_many")
            knowledge.get_by_role("textbox", name="关系说明", exact=True).fill("订单对应支付流水")
            knowledge.get_by_role("button", name="保存知识库", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("数据库知识库已保存。", exact=True)).to_be_visible()
            knowledge.get_by_role("button", name="关闭数据库知识库", exact=True).click()
            window.get_by_role("button", name="数据库知识库").click()
            knowledge.get_by_role("button", name="orders", exact=True).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="业务别名", exact=True)).to_have_value("订单流水")
            knowledge.get_by_role("button", name="表关系", exact=True).click()
            knowledge.get_by_role("button", name="编辑", exact=True).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="关系说明", exact=True)).to_have_value("订单对应支付流水")

            received = []

            def preview_document(route):
                received.append(route.request.post_data_json["section"])
                if len(received) == 2:
                    route.fulfill(status=504, json={
                        "code": "API_AI_TIMEOUT", "message": "模型分析超时", "request_id": "fixture-import-timeout",
                    })
                    return
                if len(received) == 3:
                    route.fulfill(status=200, json={"table_notes": [], "relations": [], "unmatched": []})
                    return
                route.fulfill(status=200, json={
                    "table_notes": [
                        {"name": "orders", "description": "模型建议的订单说明", "aliases": ["交易单"], "fields": [
                            {"name": "status", "description": "订单支付状态", "unit": "", "values": "paid = 已支付"},
                        ]},
                        {"name": "payment_records", "description": "支付记录草稿", "aliases": [], "fields": []},
                    ],
                    "relations": [{"from_table": "payment_records", "to_table": "orders", "cardinality": "many_to_one",
                                   "description": "AI 关系说明", "columns": [{"from_column": "order_ref", "to_column": "id"}],
                                   "evidence": WORD_RELATION, "source": "document"}],
                    "unmatched": ["折扣取值需要确认"],
                })

            page.route("**/databases/*/knowledge/import/preview", preview_document)
            knowledge.get_by_role("button", name="AI 文档导入", exact=True).click()
            knowledge.get_by_label("知识库文档", exact=True).set_input_files({
                "name": "数据字典.docx", "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "buffer": _dictionary_docx(extra_text="补充说明。" * 680),
            })
            knowledge.get_by_role("button", name="提交给模型分析", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("当前段落分析超时。", exact=False)).to_be_visible()
            playwright_api.expect(knowledge.get_by_text(WORD_RELATION, exact=False)).to_be_visible()
            playwright_api.expect(knowledge.get_by_text("已分析 1 / 2 段", exact=True)).to_be_visible()
            knowledge.get_by_role("button", name="继续分析", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("已分析 2 / 2 段", exact=True)).to_be_visible()
            knowledge.get_by_text("待核对 · 1 项", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("折扣取值需要确认", exact=True)).to_be_visible()
            assert len(received) == 3 and received[0] != received[1] == received[2]
            assert "orders.status | 支付状态，paid = 已支付" in received[0]
            assert "synthetic-document-credential" not in received[0]
            knowledge.get_by_role("checkbox", name="采用表 payment_records", exact=True).uncheck()
            knowledge.get_by_role("button", name="填入所选草稿", exact=False).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="表说明", exact=True)).to_have_value("保存各笔交易订单")
            playwright_api.expect(knowledge.get_by_role("textbox", name="业务别名", exact=True)).to_have_value("订单流水、交易单")
            knowledge.locator(".wb-sql-knowledge-field summary").get_by_text("status", exact=True).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="取值规则 status", exact=True)).to_have_value("paid = 已支付")
            knowledge.get_by_role("button", name="payment_records", exact=True).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="表说明", exact=True)).to_have_value("")
            knowledge.get_by_role("button", name="表关系", exact=True).click()
            knowledge.get_by_role("button", name="编辑", exact=True).click()
            playwright_api.expect(knowledge.get_by_role("textbox", name="关系说明", exact=True)).to_have_value("订单对应支付流水")
            knowledge.get_by_role("button", name="保存知识库", exact=True).click()
            playwright_api.expect(knowledge.get_by_text("数据库知识库已保存。", exact=True)).to_be_visible()
            knowledge.get_by_role("button", name="关闭数据库知识库", exact=True).click()

            window.get_by_role("button", name="orders", exact=True).click()
            grid = window.get_by_role("table", name="orders 数据")
            playwright_api.expect(grid.get_by_role("cell", name="pending", exact=True).first).to_be_visible()
            window.get_by_role("button", name="表结构", exact=True).click()
            playwright_api.expect(window.get_by_role("table", name="orders 表结构").get_by_text("amount", exact=True)).to_be_visible()
            window.get_by_role("button", name="数据视图", exact=True).click()
            window.get_by_label("筛选字段").select_option("status")
            window.get_by_label("筛选数据").fill("pend")
            window.get_by_role("button", name="筛选", exact=True).click()
            playwright_api.expect(grid.get_by_role("cell", name="paid", exact=True)).to_have_count(0)

            window.get_by_role("button", name="查询 1", exact=False).first.click()
            editor = window.get_by_role("textbox", name="SQL 语句")
            script = "SELECT 21 AS total; SELECT 32 AS next_total;"
            editor.fill(script)
            window.get_by_role("button", name="执行全部", exact=True).click()
            window.get_by_role("button", name="结果 2", exact=False).click()
            playwright_api.expect(window.get_by_role("cell", name="32", exact=True)).to_be_visible()
            editor.evaluate("(editor, i) => editor.setSelectionRange(0, i)", script.index(";") + 1)
            editor.dispatch_event("select")
            window.get_by_role("button", name="执行选中", exact=True).click()
            playwright_api.expect(window.get_by_role("cell", name="21", exact=True)).to_be_visible()
            playwright_api.expect(window.get_by_role("button", name="结果 2", exact=False)).to_have_count(0)
            window.get_by_role("button", name="历史记录", exact=True).click()
            playwright_api.expect(window.locator(".wb-sql-history-row")).to_have_count(2)
            window.locator(".wb-sql-history-row").last.click()
            playwright_api.expect(editor).to_have_value(script)
            playwright_api.expect(window.get_by_text("历史快照", exact=True)).to_be_visible()

            box = window.bounding_box()
            title = window.locator(".wb-sql-titlebar").bounding_box()
            page.mouse.move(title["x"] + 170, title["y"] + 20)
            page.mouse.down()
            page.mouse.move(title["x"] + 110, title["y"] + 32, steps=5)
            page.mouse.up()
            moved = window.bounding_box()
            assert moved["x"] < box["x"] - 30
            handle = window.get_by_role("button", name="调整 SQL 窗口大小").bounding_box()
            page.mouse.move(handle["x"] + 7, handle["y"] + 7)
            page.mouse.down()
            page.mouse.move(handle["x"] + 42, handle["y"] + 31, steps=5)
            page.mouse.up()
            adjusted = window.bounding_box()
            assert adjusted["width"] > moved["width"] + 15 and adjusted["height"] > moved["height"] + 10
            window.get_by_role("button", name="最小化 SQL 执行器").click()
            playwright_api.expect(window).to_be_hidden()
            page.get_by_role("button", name="还原 SQL 执行器").click()
            playwright_api.expect(window).to_be_visible()
            playwright_api.expect(editor).to_have_value(script)

            page.route("**/databases/*/ai-sql", lambda route: route.fulfill(
                status=200, json={
                    "sql": "SELECT COUNT(*) AS total FROM orders;", "summary": "统计订单行数。",
                    "context": {"tables": ["orders", "payment_records"], "total_tables": 25, "limited": True, "relations": [{
                        "from_table": "orders", "to_table": "payment_records", "source": "manual",
                        "description": "订单对应支付流水", "columns": [{"from_column": "id", "to_column": "order_ref"}],
                    }]},
                },
            ))
            window.get_by_role("button", name="AI 生成 SQL", exact=True).click()
            ai_panel = window.get_by_role("complementary", name="AI 生成 SQL")
            ai_panel.get_by_role("button", name="统计记录数量").click()
            ai_panel.get_by_role("button", name="生成 SQL", exact=True).click()
            playwright_api.expect(ai_panel.get_by_role("textbox", name="生成的 SQL")).to_have_value("SELECT COUNT(*) AS total FROM orders;")
            ai_panel.get_by_text("本次参考结构", exact=False).click()
            playwright_api.expect(ai_panel.get_by_text("orders、payment_records", exact=True)).to_be_visible()
            playwright_api.expect(ai_panel.get_by_text("订单对应支付流水", exact=False)).to_be_visible()
            playwright_api.expect(ai_panel.get_by_text("本次参考 2 / 25 张可见表", exact=False)).to_be_visible()
            ai_panel.get_by_role("button", name="填入编辑器").click()
            playwright_api.expect(editor).to_have_value("SELECT COUNT(*) AS total FROM orders;")
            ai_panel.get_by_role("button", name="运行草稿").click()
            page.get_by_role("alertdialog", name="确认执行 AI 生成的 SQL").get_by_role("button", name="确认").click()
            playwright_api.expect(window.get_by_role("cell", name="61", exact=True)).to_be_visible()
            window.get_by_role("button", name="关闭 SQL 执行器").click()
            playwright_api.expect(page.get_by_role("button", name="添加到 " + project_name)).to_be_visible()
            debug = page.request.post(ORIGIN + PREFIX + "/debug", headers=headers, data={
                "request": {"target_id": "local-demo", "method": "GET", "path": "/items/1"},
            })
            assert debug.ok, debug.text()
            assert debug.json()["status"] == "completed", debug.text()
            assert debug.json()["steps"][0]["result"]["status_code"] == 200
        finally:
            browser.close()
