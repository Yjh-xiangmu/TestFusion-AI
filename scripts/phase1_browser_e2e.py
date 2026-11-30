"""Run against Start-TestFusion.ps1 -TestDatabase with Python Playwright installed."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import unittest
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "storage" / "phase1"
USER_SITE = "http://127.0.0.1:5173"
ADMIN_SITE = "http://127.0.0.1:5174"
API_PREFIX = "/api/v1"
ROUTES = (
    ("工作台", "/dashboard", 1),
    ("项目管理", "/projects", 3),
    ("需求管理", "/requirements", 4),
    ("测试用例管理", "/cases", 4),
    ("测试计划", "/plans", 5),
    ("测试执行", "/runs", 5),
    ("Bug 管理", "/defects", 5),
    ("接口测试", "/api-tests", None),
    ("性能测试", "/performance", 9),
    ("Web UI 测试", "/web-ui", 10),
    ("APP 测试", "/mobile", 11),
    ("数据库测试", "/database-tests", 12),
    ("安全测试", "/security-tests", 12),
    ("场景编排", "/scenarios", 12),
    ("AI 智能中心", "/ai", 7),
    ("AI 模型配置", "/ai/models", None),
    ("测试报告", "/reports", 5),
    ("团队管理", "/teams", 3),
    ("系统设置", "/settings", 2),
    ("个人中心", "/profile", 1),
)
ADMIN_ROUTES = (
    ("管理总览", "/overview", 1),
    ("用户与审核", "/users", None),
    ("角色权限", "/roles", 2),
    ("团队", "/teams", 3),
    ("审计", "/audit", 2),
    ("模型与调用", "/models", 6),
    ("Prompt 模板", "/prompts", 7),
    ("任务队列", "/tasks", 8),
    ("执行节点", "/nodes", 8),
    ("设备", "/devices", 11),
    ("存储", "/storage", 13),
    ("平台监控", "/monitoring", 13),
    ("公告", "/announcements", 13),
    ("平台配置", "/settings", 2),
)


def test_account(prefix: str = "tfqa") -> tuple[str, str, str]:
    username = prefix + secrets.token_hex(6)
    return username, f"{username}@example.com", "Qa1!" + secrets.token_urlsafe(24)


def test_only() -> None:
    profile = RUNTIME / "active-profile.txt"
    if not profile.is_file() or profile.read_text(encoding="utf-8") != "test":
        raise RuntimeError("Start the isolated instance with Start-TestFusion.ps1 -TestDatabase.")


def create_test_admin(account: tuple[str, str, str]) -> None:
    bootstrap = '''
import json
import sys
from sqlalchemy.orm import Session
from app.config import get_settings
from app.db import get_engine
from app.services import bootstrap_admin

settings = get_settings()
if (settings.db_host, settings.db_port, settings.db_name) != (
    "127.0.0.1", 3307, "testfusion_ai_test",
):
    raise RuntimeError("The browser fixture may only write the isolated test schema.")
with Session(get_engine(), expire_on_commit=False) as session:
    result = bootstrap_admin(session, *json.load(sys.stdin))
    if not result.created:
        raise RuntimeError("The generated browser fixture already exists.")
'''
    backend = ROOT / "backend"
    config = {
        key: value for key, value in os.environ.items()
        if key.upper() not in {
            "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD",
            "MIGRATION_DB_USER", "MIGRATION_DB_PASSWORD", "TF_ENV_FILE",
        }
    }
    config["TF_ENV_FILE"] = str(RUNTIME / "test.env")
    subprocess.run(
        [str(backend / ".venv" / "Scripts" / "python.exe"), "-c", bootstrap],
        cwd=backend, env=config, input=json.dumps(account), text=True, check=True, timeout=20,
    )


def location(site: str, path: str) -> re.Pattern[str]:
    return re.compile(re.escape(site + path) + r"(?:\?.*)?$")


def submit(page: Page, button: str, endpoint: str) -> int:
    with page.expect_response(lambda response: (
        response.request.method == "POST" and response.url.endswith(API_PREFIX + endpoint)
    )) as result:
        page.get_by_role("button", name=button, exact=True).click()
    return result.value.status


def register(page: Page, account: tuple[str, str, str]) -> int:
    username, email, password = account
    page.goto(USER_SITE + "/register")
    for label, value in (("用户名", username), ("邮箱", email), ("密码", password), ("确认密码", password)):
        page.get_by_label(label, exact=True).fill(value)
    return submit(page, "注册", "/auth/register")


def sign_in(page: Page, site: str, identifier: str, password: str) -> int:
    page.goto(site + "/login")
    page.get_by_label("用户名或邮箱", exact=True).fill(identifier)
    page.get_by_label("密码", exact=True).fill(password)
    return submit(page, "登录", "/auth/login")


class PhaseOneBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        test_only()
        cls.member = test_account()
        cls.admin = test_account("tfqaadmin")
        create_test_admin(cls.admin)

        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        channel = os.environ.get("TF_TEST_BROWSER", "chrome")
        if channel not in {"chrome", "msedge"}:
            raise ValueError("TF_TEST_BROWSER must be chrome or msedge.")
        cls.browser = playwright.chromium.launch(channel=channel, args=[
            "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        cls.addClassCleanup(cls.browser.close)
        print(f"Using {channel} {cls.browser.version} against the isolated test profile.", flush=True)
        with cls.browser.new_context() as context:
            page = context.new_page()
            if register(page, cls.member) != 201:
                raise AssertionError("The browser fixture could not register on the test profile.")
            expect(page).to_have_url(location(USER_SITE, "/login"))

    def setUp(self) -> None:
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 1000}, color_scheme="light")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(7000)

    def member_sign_in(self) -> None:
        self.assertEqual(sign_in(self.page, USER_SITE, self.member[0], self.member[2]), 200)
        expect(self.page).to_have_url(location(USER_SITE, "/dashboard"))

    def test_public_sessions_guard_private_pages(self) -> None:
        for site, path in ((USER_SITE, "/profile"), (ADMIN_SITE, "/overview")):
            with self.subTest(site=site):
                self.page.goto(site + path)
                expect(self.page).to_have_url(location(site, "/login"))
                self.assertEqual(self.context.request.get(site + API_PREFIX + "/me").status, 401)

    def test_registration_creates_account_usable_by_email(self) -> None:
        account = test_account()
        self.assertEqual(register(self.page, account), 201)
        expect(self.page).to_have_url(location(USER_SITE, "/login"))
        expect(self.page.get_by_text("注册成功，请登录。", exact=True)).to_be_visible()
        self.assertEqual(sign_in(self.page, USER_SITE, account[1], account[2]), 200)
        expect(self.page).to_have_url(location(USER_SITE, "/dashboard"))

    def test_duplicate_username_and_email_are_rejected(self) -> None:
        candidate = test_account()
        duplicates = (
            ("用户名", (self.member[0], candidate[1], candidate[2])),
            ("邮箱", (candidate[0], self.member[1], candidate[2])),
        )
        for field, duplicate in duplicates:
            with self.subTest(field=field):
                self.assertEqual(register(self.page, duplicate), 409)
                expect(self.page).to_have_url(location(USER_SITE, "/register"))
                expect(self.page.get_by_text(re.compile("已存在|已使用|已注册|已被使用|已占用")).first).to_be_visible()

    def test_registration_password_mismatch_has_a_form_error(self) -> None:
        username, email, password = test_account()
        self.page.goto(USER_SITE + "/register")
        for label, value in (("用户名", username), ("邮箱", email), ("密码", password), ("确认密码", password + "x")):
            self.page.get_by_label(label, exact=True).fill(value)
        self.page.get_by_role("button", name="注册", exact=True).click()
        expect(self.page.get_by_role("alert")).to_contain_text("不一致")
        expect(self.page).to_have_url(location(USER_SITE, "/register"))

    def test_password_error_leaves_user_signed_out(self) -> None:
        self.assertEqual(sign_in(self.page, USER_SITE, self.member[0], "Wrong!" + self.member[2]), 401)
        expect(self.page).to_have_url(location(USER_SITE, "/login"))
        expect(self.page.get_by_role("alert")).to_be_visible()
        self.assertEqual(self.context.request.get(USER_SITE + API_PREFIX + "/me").status, 401)

    def verify_navigation(self, site: str, routes: tuple[tuple[str, str, int | None], ...]) -> None:
        navigation = self.page.get_by_role("navigation", name="主导航")
        expect(navigation.get_by_role("link")).to_have_count(len(routes))
        for title, path, stage in routes:
            with self.subTest(path=path):
                link = navigation.get_by_role("link", name=title, exact=True)
                expect(link).to_have_attribute("href", path)
                link.click()
                expect(self.page).to_have_url(location(site, path))
                expect(link).to_have_attribute("aria-current", "page")
                main = self.page.get_by_role("main")
                expect(main.get_by_role("heading", level=1, name=title, exact=True)).to_be_visible()
                if stage is not None and stage > 1:
                    expect(main.get_by_text(re.compile("待开发")).first).to_be_visible()
                    stage_text = re.compile(rf"阶段\s*{stage}\b|第\s*{stage}\s*阶段")
                    expect(main.get_by_text(stage_text).first).to_be_visible()

    def test_all_twenty_navigation_destinations(self) -> None:
        self.member_sign_in()
        self.verify_navigation(USER_SITE, ROUTES)

    def test_all_admin_navigation_destinations(self) -> None:
        self.assertEqual(sign_in(self.page, ADMIN_SITE, self.admin[0], self.admin[2]), 200)
        expect(self.page).to_have_url(location(ADMIN_SITE, "/overview"))
        self.verify_navigation(ADMIN_SITE, ADMIN_ROUTES)

    def test_dashboard_empty_state_matches_live_summary(self) -> None:
        self.member_sign_in()
        summary = self.context.request.get(USER_SITE + API_PREFIX + "/dashboard/summary")
        self.assertEqual(summary.status, 200)
        self.assertTrue(summary.json()["modules"])
        self.assertEqual(set(summary.json()["modules"].values()), {"unavailable"})
        expect(self.page.get_by_role("main").get_by_text(re.compile("暂无数据")).first).to_be_visible()

    def test_api_debugger_sends_requests_and_evaluates_assertions(self) -> None:
        self.member_sign_in()
        self.page.goto(USER_SITE + "/api-tests")
        expect(self.page.get_by_role("heading", name="接口测试", exact=True)).to_be_visible()
        editor = self.page.get_by_role("form", name="接口请求编辑器")
        path = editor.get_by_label("接口 URL 或路径", exact=True)
        method = editor.get_by_label("请求方法", exact=True)
        status = editor.get_by_label("预期状态码", exact=True)
        body = self.page.locator('pre[aria-label="响应正文"]')

        def run() -> dict:
            with self.page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(API_PREFIX + "/api-tests/debug")) as event:
                self.page.get_by_role("button", name="发送请求", exact=True).click()
            self.assertEqual(event.value.status, 200)
            return event.value.json()["steps"][0]["result"]

        path.fill("/items/1")
        editor.get_by_role("button", name="断言", exact=True).click()
        status.fill("200")
        editor.get_by_role("button", name="添加断言", exact=True).click()
        editor.get_by_label("断言 2", exact=True).select_option("json_field")
        editor.get_by_label("字段路径", exact=True).fill("id")
        editor.get_by_label("预期值 2", exact=True).fill("1")
        response = run()
        self.assertEqual((response["status"], response["status_code"]), ("passed", 200))
        self.assertEqual([item["passed"] for item in response["assertions"]], [True, True])
        self.assertEqual(json.loads(response["body"])["id"], 1)
        expect(body).to_contain_text("示例物料")

        path.fill("/items/999999999")
        response = run()
        self.assertEqual((response["status"], response["status_code"]), ("failed", 404))
        expect(self.page.get_by_role("region", name="请求结果")).to_contain_text("404")

        name = "QA-" + secrets.token_hex(6)
        method.select_option("POST")
        path.fill("/items")
        status.fill("201")
        editor.get_by_label("字段路径", exact=True).fill("name")
        editor.get_by_label("预期值 2", exact=True).fill(json.dumps(name))
        editor.get_by_role("button", name="请求体", exact=True).click()
        editor.get_by_label("请求体格式", exact=True).select_option("json")
        editor.get_by_label("JSON 请求体", exact=True).fill(json.dumps({"name": name}))
        response = run()
        self.assertEqual((response["status"], response["status_code"]), ("passed", 201))
        item = json.loads(response["body"])
        self.assertEqual(item["name"], name)
        expect(body).to_contain_text(name)

        method.select_option("GET")
        path.fill(f"/items/{item['id']}")
        editor.get_by_role("button", name="断言", exact=True).click()
        status.fill("200")
        self.assertEqual(json.loads(run()["body"]), item)

        with self.browser.new_context() as other:
            page = other.new_page()
            self.assertEqual(sign_in(page, USER_SITE, self.admin[0], self.admin[2]), 200)
            account = other.request.get(USER_SITE + API_PREFIX + "/me").json()
            denied = other.request.post(USER_SITE + API_PREFIX + "/api-tests/debug", headers={
                "Origin": USER_SITE, "X-CSRF-Token": account["csrf_token"],
            }, data={"request": {"target_id": "local-demo", "method": "GET", "path": f"/items/{item['id']}"}})
            self.assertEqual(denied.status, 200)
            self.assertEqual(denied.json()["steps"][0]["result"]["status_code"], 404)

        self.page.reload()
        expect(self.page.get_by_role("heading", name="接口测试", exact=True)).to_be_visible()

    def test_api_editor_accepts_full_urls_and_fills_a_pasted_curl_request(self) -> None:
        self.member_sign_in()
        self.page.goto(USER_SITE + "/api-tests")
        editor = self.page.get_by_role("form", name="接口请求编辑器")
        address = editor.get_by_label("接口 URL 或路径", exact=True)
        send = editor.get_by_role("button", name="发送请求", exact=True)

        github = "https://github.com/Yjh-xiangmu/TestFusion-AI"
        address.fill(github)
        address.press("Tab")
        expect(address).to_have_value(github)
        expect(editor.get_by_label("参数名 1")).to_have_count(0)
        expect(send).to_be_enabled()
        expect(editor.get_by_text("直接发送到当前公开 URL。", exact=True)).to_be_visible()

        def capture_public(route):
            submitted = route.request.post_data_json
            self.assertTrue(submitted["public_read"])
            self.assertEqual(submitted["request"]["origin"], "https://github.com")
            route.fulfill(status=422, json={"code": "FIXTURE_NO_NETWORK", "message": "浏览器用例已捕获请求。"})

        self.page.route("**/api/v1/api-tests/debug", capture_public)
        send.click()
        expect(self.page.get_by_text("浏览器用例已捕获请求。", exact=True)).to_be_visible()
        self.page.unroute("**/api/v1/api-tests/debug", capture_public)

        local = "http://127.0.0.1:8001/items/1"
        address.fill(local + "?include_details=true")
        address.press("Tab")
        expect(address).to_have_value(local)
        expect(editor.get_by_label("参数名 1")).to_have_value("include_details")
        expect(editor.get_by_label("值 1")).to_have_value("true")
        expect(send).to_be_enabled()

        captured = f'curl "{local}" -H "X-Test-Label: clipboard"'
        with self.page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/api-tests/import")) as event:
            address.evaluate("""(field, text) => {
                const clipboardData = new DataTransfer();
                clipboardData.setData('text/plain', text);
                field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
            }""", captured)
        self.assertEqual(event.value.status, 200)
        expect(editor.get_by_text("已填入请求，可继续编辑。")).to_be_visible()
        editor.get_by_role("button", name="请求头", exact=True).click()
        expect(editor.get_by_label("请求头名 1")).to_have_value("x-test-label")
        editor.get_by_label("值 1").fill("edited")
        with self.page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/api-tests/debug")) as run:
            send.click()
        self.assertEqual(run.value.status, 200)
        self.assertEqual(json.loads(run.value.json()["steps"][0]["result"]["body"])["test_label"], "edited")

    def test_api_editor_imports_request_parts_and_adds_manual_fields(self) -> None:
        self.member_sign_in()
        self.page.goto(USER_SITE + "/api-tests")
        editor = self.page.get_by_role("form", name="接口请求编辑器")
        editor.get_by_label("请求方法", exact=True).select_option("POST")
        editor.get_by_label("接口 URL 或路径", exact=True).fill("/items")

        def paste(button: str, source: str) -> None:
            self.page.evaluate("""text => {
                Object.defineProperty(navigator, 'clipboard', {
                    configurable: true, value: {readText: async () => text},
                });
            }""", source)
            with self.page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/api-tests/import")) as event:
                editor.get_by_role("button", name=button, exact=True).click()
            self.assertEqual(event.value.status, 200)

        editor.get_by_role("button", name="请求头", exact=True).click()
        paste("粘贴导入请求头", "Content-Type: application/json")
        expect(editor.get_by_label("请求头名 1")).to_have_value("content-type")
        editor.get_by_role("button", name="添加请求头", exact=True).click()
        editor.get_by_label("请求头名 2").fill("X-Test-Label")
        editor.get_by_label("值 2", exact=True).fill("added-locally")

        editor.get_by_role("button", name="请求体", exact=True).click()
        paste("粘贴导入请求体", '{name: "fixture"}')
        editor.get_by_role("button", name="添加字段", exact=True).click()
        editor.get_by_label("JSON 字段名", exact=True).fill("count")
        editor.get_by_label("JSON 字段值", exact=True).fill("2")
        editor.get_by_role("button", name="加入请求体", exact=True).click()
        self.assertEqual(json.loads(editor.get_by_label("JSON 请求体", exact=True).input_value()), {"name": "fixture", "count": 2})
        expect(editor.get_by_label("接口 URL 或路径", exact=True)).to_have_value("/items")
        editor.get_by_role("button", name="请求头", exact=True).click()
        expect(editor.get_by_label("值 2", exact=True)).to_have_value("added-locally")

    def test_api_request_tabs_and_chain_run_from_the_workbench(self) -> None:
        self.member_sign_in()
        self.page.goto(USER_SITE + "/api-tests")
        first_name = "创建物料 " + secrets.token_hex(4)
        second_name = "查询物料 " + secrets.token_hex(4)
        editor = self.page.get_by_role("form", name="接口请求编辑器")
        self.page.get_by_label("请求名称", exact=True).fill(first_name)
        editor.get_by_label("请求方法", exact=True).select_option("POST")
        editor.get_by_label("接口 URL 或路径", exact=True).fill("/items")
        editor.get_by_role("button", name="请求体", exact=True).click()
        editor.get_by_label("请求体格式", exact=True).select_option("json")
        editor.get_by_label("JSON 请求体", exact=True).fill('{"name":"链路物料"}')
        self.page.get_by_role("button", name="加入链路", exact=True).click()
        expect(self.page.get_by_text("1 个请求", exact=True)).to_be_visible()

        self.page.get_by_role("button", name="新建请求标签", exact=True).click()
        self.page.get_by_label("请求名称", exact=True).fill(second_name)
        editor.get_by_label("接口 URL 或路径", exact=True).fill("/items/{{item_id}}")
        self.page.get_by_role("button", name="加入链路", exact=True).click()
        expect(self.page.get_by_text("2 个请求", exact=True)).to_be_visible()
        tabs = self.page.get_by_role("group", name="打开的请求")
        tabs.get_by_role("button", name=re.compile(re.escape(first_name))).first.click()
        expect(editor.get_by_label("JSON 请求体", exact=True)).to_have_value('{"name":"链路物料"}')

        self.page.get_by_role("button", name="编排并运行", exact=True).click()
        chain = self.page.get_by_role("region", name="编排接口链路")
        chain.get_by_label("链路名称").fill("物料链路 " + secrets.token_hex(4))
        chain.get_by_text("提取变量给后续步骤", exact=True).first.click()
        chain.get_by_role("button", name="添加提取规则").first.click()
        chain.get_by_label("变量名", exact=True).fill("item_id")
        chain.get_by_label("字段或头名称").fill("$.id")
        expect(chain.get_by_text("{{item_id}}", exact=True)).to_be_visible()
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       re.search(r"/api-tests/scenarios/\d+/run$", response.url) is not None) as event:
            chain.get_by_role("button", name="运行链路", exact=True).click()
        self.assertEqual(event.value.status, 200)
        actual = event.value.json()["steps"]
        self.assertEqual([step["name"] for step in actual], [first_name, second_name])
        self.assertEqual([step["result"]["status_code"] for step in actual], [201, 200])
        expect(self.page.get_by_role("region", name="链路本次结果")).to_contain_text("实际执行 2 个步骤")

    def test_api_ai_action_uses_the_current_request_as_its_source(self) -> None:
        self.member_sign_in()
        self.page.goto(USER_SITE + "/api-tests")
        self.page.get_by_label("请求名称", exact=True).fill("物料查询")
        self.page.get_by_role("button", name="AI 生成用例", exact=True).click()
        expect(self.page.get_by_role("heading", name="分析对象", exact=True)).to_be_visible()
        expect(self.page.get_by_text("物料查询", exact=True)).to_be_visible()
        expect(self.page.get_by_role("link", name="配置模型", exact=True)).to_be_visible()

    def test_api_workbench_batch_records_dataset_rows_and_denies_other_accounts(self) -> None:
        self.member_sign_in()
        api = USER_SITE + API_PREFIX
        token = self.context.request.get(api + "/me").json()["csrf_token"]
        prefix = "batch-" + secrets.token_hex(5)

        def create(resource: str, payload: dict) -> dict:
            response = self.context.request.post(api + "/api-tests/" + resource, data=payload, headers={
                "Origin": USER_SITE, "X-CSRF-Token": token,
            })
            self.assertEqual(response.status, 201)
            return response.json()

        collection = create("collections", {"name": prefix})
        first = create("cases", {"name": prefix + " create", "collection_id": collection["id"], "request": {
            "target_id": "local-demo", "method": "POST", "path": "/items",
            "json_body": {"name": "{{item_name}}"}, "assertions": [{"kind": "status", "expected": 201}],
            "extract": [{"name": "item_id", "source": "json", "field": "id"}],
        }})
        second = create("cases", {"name": prefix + " read", "collection_id": collection["id"], "request": {
            "target_id": "local-demo", "method": "GET", "path": "/items/{{item_id}}",
            "assertions": [{"kind": "status", "expected": 200}],
        }})
        scenario = create("scenarios", {"name": prefix, "steps": [{"case_id": first["id"]}, {"case_id": second["id"]}]})
        dataset = create("datasets", {"name": prefix, "rows": [{"item_name": "row-one"}, {"item_name": "row-two"}]})

        self.page.goto(USER_SITE + "/api-tests")
        self.page.get_by_role("button", name="批量与报告", exact=True).click()
        self.page.get_by_label("任务名称", exact=True).fill(prefix)
        self.page.get_by_label("执行来源", exact=True).select_option("scenario")
        self.page.get_by_label("执行链路", exact=True).select_option(str(scenario["id"]))
        self.page.get_by_label("数据集", exact=True).select_option(str(dataset["id"]))
        with self.page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/api-tests/jobs")) as event:
            self.page.get_by_role("button", name="提交批量任务").click()
        self.assertEqual(event.value.status, 202)
        job = event.value.json()
        expect(self.page.get_by_role("progressbar", name="批量任务进度")).to_have_attribute("value", "4", timeout=20_000)
        report = self.context.request.get(api + "/api-tests/jobs/" + str(job["id"]) + "/report").json()
        self.assertEqual(report["job"]["counts"], {"passed": 4})
        observed = [(step["row_number"], step["step_number"], json.loads(step["result"]["body"])["name"]) for step in report["steps"]]
        self.assertEqual(observed, [(1, 1, "row-one"), (1, 2, "row-one"), (2, 1, "row-two"), (2, 2, "row-two")])

        with self.browser.new_context() as other:
            self.assertEqual(sign_in(other.new_page(), USER_SITE, self.admin[0], self.admin[2]), 200)
            self.assertEqual(other.request.get(api + "/api-tests/jobs/" + str(job["id"])).status, 404)
            foreign_token = other.request.get(api + "/me").json()["csrf_token"]
            denied = other.request.post(api + "/api-tests/cases/" + str(first["id"]) + "/run", data={}, headers={
                "Origin": USER_SITE, "X-CSRF-Token": foreign_token,
            })
            self.assertEqual(denied.status, 404)

    def test_profile_and_navigation_survive_reload_and_history(self) -> None:
        self.member_sign_in()
        navigation = self.page.get_by_role("navigation", name="主导航")
        navigation.get_by_role("link", name="项目管理", exact=True).click()
        navigation.get_by_role("link", name="个人中心", exact=True).click()
        expect(self.page).to_have_url(location(USER_SITE, "/profile"))
        self.page.reload()
        main = self.page.get_by_role("main")
        expect(main.get_by_role("heading", level=1, name="个人中心", exact=True)).to_be_visible()
        expect(main.get_by_text(self.member[0], exact=True).first).to_be_visible()
        expect(main.get_by_text(self.member[1], exact=True).first).to_be_visible()
        self.page.go_back()
        expect(self.page).to_have_url(location(USER_SITE, "/projects"))
        expect(main.get_by_role("heading", level=1, name="项目管理", exact=True)).to_be_visible()

    def test_desktop_navigation_collapse_preserves_accessible_links(self) -> None:
        self.member_sign_in()
        self.page.get_by_role("button", name="折叠导航").click()
        expand = self.page.get_by_role("button", name="展开导航")
        expect(expand).to_have_attribute("aria-expanded", "false")
        navigation = self.page.get_by_role("navigation", name="主导航")
        navigation.get_by_role("link", name="项目管理", exact=True).click()
        expect(self.page).to_have_url(location(USER_SITE, "/projects"))
        expand.click()
        expect(self.page.get_by_role("button", name="折叠导航")).to_have_attribute("aria-expanded", "true")

    def test_dark_theme_is_restored_on_reload(self) -> None:
        self.member_sign_in()
        self.page.get_by_role("button", name="切换深色主题").click()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.reload()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "dark")
        self.page.get_by_role("button", name="切换浅色主题").click()
        expect(self.page.locator("html")).to_have_attribute("data-theme", "light")

    def test_member_admin_route_and_api_are_denied(self) -> None:
        self.member_sign_in()
        for path in ("/overview", "/users"):
            self.page.goto(ADMIN_SITE + path)
            expect(self.page.get_by_role("heading", level=1, name="无管理权限", exact=True)).to_be_visible()
            denied = self.context.request.get(ADMIN_SITE + API_PREFIX + "/admin" + path)
            self.assertEqual(denied.status, 403)

    def test_admin_can_search_registered_users(self) -> None:
        self.assertEqual(sign_in(self.page, ADMIN_SITE, self.admin[0], self.admin[2]), 200)
        self.page.get_by_role("navigation", name="主导航").get_by_role("link", name="用户与审核").click()
        search = self.page.get_by_role("searchbox", name="用户名或邮箱")
        search.fill(self.member[1].upper())
        self.page.get_by_role("button", name="搜索", exact=True).click()
        table = self.page.get_by_role("table", name="用户列表")
        expect(table.get_by_role("cell", name=self.member[1], exact=True)).to_be_visible()
        expect(table.get_by_role("row")).to_have_count(2)
        search.fill(secrets.token_hex(16))
        search.press("Enter")
        expect(self.page.get_by_text("没有符合条件的用户", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="清除", exact=True).click()
        expect(table).to_be_visible()

    def test_admin_creates_member_and_resets_password(self) -> None:
        self.assertEqual(sign_in(self.page, ADMIN_SITE, self.admin[0], self.admin[2]), 200)
        self.page.get_by_role("navigation", name="主导航").get_by_role("link", name="用户与审核").click()
        member = test_account("tfqaadmincreated")
        self.page.get_by_role("button", name="新建用户", exact=True).click()
        create = self.page.get_by_role("dialog", name="新建用户")
        for label, value in (("用户名", member[0]), ("邮箱", member[1]), ("初始密码", member[2]), ("确认密码", member[2])):
            create.get_by_label(label, exact=True).fill(value)
        self.assertEqual(submit(self.page, "创建用户", "/admin/users"), 201)
        expect(create).to_be_hidden()
        row = self.page.get_by_role("row").filter(has=self.page.get_by_role("rowheader", name=member[0], exact=True))
        expect(row).to_contain_text("成员")

        with self.browser.new_context() as member_context:
            member_page = member_context.new_page()
            self.assertEqual(sign_in(member_page, USER_SITE, member[0], member[2]), 200)
            row.get_by_role("button", name="重置密码", exact=True).click()
            reset = self.page.get_by_role("dialog", name="重置密码")
            password = "Qa1!" + secrets.token_urlsafe(24)
            reset.get_by_label("新密码", exact=True).fill(password)
            reset.get_by_label("确认密码", exact=True).fill(password)
            with self.page.expect_response(lambda reply: reply.request.method == "POST" and reply.url.endswith("/reset-password")) as response:
                reset.get_by_role("button", name="确认重置", exact=True).click()
            self.assertEqual(response.value.status, 204)
            expect(reset).to_be_hidden()
            self.assertEqual(member_context.request.get(USER_SITE + API_PREFIX + "/me").status, 401)
            self.assertEqual(sign_in(member_page, USER_SITE, member[0], member[2]), 401)
            self.assertEqual(sign_in(member_page, USER_SITE, member[0], password), 200)

    def test_admin_receives_real_counts(self) -> None:
        self.assertEqual(sign_in(self.page, ADMIN_SITE, self.admin[0], self.admin[2]), 200)
        expect(self.page).to_have_url(location(ADMIN_SITE, "/overview"))
        main = self.page.get_by_role("main")
        expect(main.get_by_role("heading", level=1, name="管理总览", exact=True)).to_be_visible()
        counts = self.context.request.get(ADMIN_SITE + API_PREFIX + "/admin/overview")
        self.assertEqual(counts.status, 200)
        overview = counts.json()
        self.assertEqual(overview["database"], "ready")
        for label, key in (("用户数", "users"), ("管理员数", "administrators"), ("有效会话", "active_sessions")):
            with self.subTest(key=key):
                self.assertIsInstance(overview[key], int)
                self.assertGreater(overview[key], 0)
                expect(main.get_by_text(label, exact=True)).to_be_visible()
                expect(main.locator(f'[data-stat="{key}"]')).to_have_text(str(overview[key]))

    def test_logout_revokes_old_cookie_in_the_backend(self) -> None:
        self.member_sign_in()
        cookies = self.context.cookies(USER_SITE + API_PREFIX + "/me")
        cookie = next(cookie for cookie in cookies if cookie["name"] == "testfusion_session")
        self.assertTrue(cookie["httpOnly"])
        self.page.get_by_role("button", name="退出登录", exact=True).click()
        dialog = self.page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="取消", exact=True).click()
        expect(dialog).to_be_hidden()
        self.assertEqual(self.context.request.get(USER_SITE + API_PREFIX + "/me").status, 200)
        self.page.get_by_role("button", name="退出登录", exact=True).click()
        self.assertEqual(submit(self.page, "确认退出", "/auth/logout"), 204)
        expect(self.page).to_have_url(location(USER_SITE, "/login"))
        with self.browser.new_context() as replay:
            response = replay.request.get(
                USER_SITE + API_PREFIX + "/me",
                headers={"Cookie": f"{cookie['name']}={cookie['value']}"},
            )
            self.assertEqual(response.status, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
