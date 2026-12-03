from dataclasses import replace
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
from uuid import uuid4

from cryptography.fernet import Fernet
import pymysql
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import ApiError
from app import api_database_execution as execution
from app.api_database_sql import validate_sql
from app.api_lab_models import ApiProjectDatabase
from app.config import PROJECT_ROOT, get_settings
from app.db import get_engine
from app.security import API_PREFIX, COOKIE_NAME
from test_routes import ORIGIN, login_with, mysql_client


PREFIX = f"{API_PREFIX}/api-tests"
PROJECTS = f"{PREFIX}/collections"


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


def _databases(project, database_id=None):
    root = f"{PREFIX}/projects/{project}/databases"
    return root if database_id is None else f"{root}/{database_id}"


def _create_project(client, headers, name):
    response = client.post(PROJECTS, headers=headers, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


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
@pytest.mark.skipif(os.getenv("TF_TEST_PROJECT_DATABASE_BROWSER") != "1", reason="Opt in to Chrome on the running test profile")
def test_project_sql_browser(mysql_client, external_mysql):
    playwright_api = pytest.importorskip("playwright.sync_api")
    runtime = PROJECT_ROOT / "storage" / "phase1"
    if (runtime / "active-profile.txt").read_text(encoding="utf-8").strip() != "test":
        pytest.fail("Run the project SQL browser test on the isolated test profile")
    client, new_data = mysql_client
    connections, _ = external_mysql
    details = new_data("browser")
    assert client.post(f"{API_PREFIX}/auth/register", json=details).status_code == 201
    login = login_with(client, details)
    assert login.status_code == 200
    headers = {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}
    project_name = "浏览器数据库验收"
    _create_project(client, headers, project_name)
    target = connections[0]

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
            playwright_api.expect(page.get_by_text("当前项目还没有数据库连接。保存连接后即可执行 SQL。")).to_be_visible()
            page.get_by_role("button", name="配置数据库", exact=True).click()
            dialog = page.get_by_role("dialog", name="配置数据库")
            dialog.get_by_role("button", name="新增连接").click()
            for label, value in (
                ("连接名称", "订单测试库"), ("主机地址", target["host"]), ("端口", str(target["port"])),
                ("用户名", target["username"]), ("密码", target["password"]),
            ):
                dialog.get_by_label(label, exact=True).fill(value)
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

            page.get_by_text("orders", exact=True).click()
            playwright_api.expect(page.get_by_text("blob_value", exact=True)).to_be_visible()
            page.get_by_role("button", name="查询前 20 行").click()
            playwright_api.expect(page.get_by_label("SQL 语句")).to_have_value(
                "SELECT * FROM " + chr(96) + "orders" + chr(96) + " LIMIT 20;",
            )
            page.get_by_role("button", name="执行 SQL", exact=True).click()
            playwright_api.expect(page.get_by_text("返回 20 行", exact=False)).to_be_visible()
            playwright_api.expect(page.get_by_role("table", name="查询结果")).to_be_visible()
            page.get_by_label("SQL 语句").fill("UPDATE orders SET amount = 12.50 WHERE id = 1")
            page.get_by_role("button", name="执行 SQL", exact=True).click()
            playwright_api.expect(page.get_by_text("只读模式下无法修改数据。", exact=False)).to_be_visible()
            page.get_by_label("只读模式").uncheck()
            page.get_by_role("button", name="执行 SQL", exact=True).click()
            page.get_by_role("alertdialog", name="确认执行 SQL").get_by_role("button", name="确认", exact=True).click()
            playwright_api.expect(page.get_by_text("影响 1 行", exact=False)).to_be_visible()
            page.get_by_role("button", name="返回项目工作台", exact=False).click()
            playwright_api.expect(page.get_by_role("button", name="添加到 " + project_name)).to_be_visible()
            debug = page.request.post(ORIGIN + PREFIX + "/debug", headers=headers, data={
                "request": {"target_id": "local-demo", "method": "GET", "path": "/items/1"},
            })
            assert debug.ok, debug.text()
            assert debug.json()["status"] == "completed", debug.text()
            assert debug.json()["steps"][0]["result"]["status_code"] == 200
        finally:
            browser.close()
