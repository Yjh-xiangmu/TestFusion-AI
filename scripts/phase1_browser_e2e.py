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
                if path == "/api-tests":
                    expect(self.page.get_by_role("heading", name=re.compile(r"接口测试工作台$"))).to_be_visible()
                    self.page.get_by_role("link", name=re.compile("TestFusion-AI")).click()
                    expect(self.page).to_have_url(location(site, "/dashboard"))
                    continue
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

    def api_change(self, resource: str, payload: dict, *, method: str = "POST", status: int = 201) -> dict:
        api = USER_SITE + API_PREFIX
        token = self.context.request.get(api + "/me").json()["csrf_token"]
        response = self.context.request.fetch(api + "/api-tests/" + resource, method=method, data=payload, headers={
            "Origin": USER_SITE, "X-CSRF-Token": token,
        })
        self.assertEqual(response.status, status, response.text())
        return response.json()

    def open_workbench(self, *, new_tab: bool = True):
        if new_tab:
            label = "调试模块 " + secrets.token_hex(4)
            project = self.api_change("collections", {"name": "调试项目 " + label})
            self.api_change("folders", {"name": label, "collection_id": project["id"]})
        self.page.goto(USER_SITE + "/api-tests")
        expect(self.page.get_by_role("heading", name=re.compile(r"接口测试工作台$"))).to_be_visible()
        if new_tab:
            self.page.get_by_role("button", name="添加到 " + label, exact=True).click()
            self.page.get_by_role("button", name="新建单接口", exact=True).click()
        return self.page.get_by_role("form", name="接口请求编辑器")

    def test_api_debugger_sends_requests_and_evaluates_assertions(self) -> None:
        self.member_sign_in()
        editor = self.open_workbench()
        address = editor.get_by_label("接口 URL 或路径")
        address.fill("http://127.0.0.1:8001/items/1")
        editor.get_by_role("button", name=re.compile(r"^断言")).click()
        for kind, field, expected in (("status", None, "200"), ("json_field", "$.id", "1")):
            index = 1 if field is None else 2
            editor.get_by_role("button", name="添加断言").click()
            editor.get_by_label("断言目标 " + str(index)).select_option(kind)
            if field:
                editor.get_by_label("断言字段 " + str(index)).fill(field)
            editor.get_by_label("断言期望值 " + str(index)).fill(expected)

        def send():
            with self.page.expect_response(lambda response: response.request.method == "POST" and
                                           response.url.endswith("/api-tests/debug")) as run:
                editor.get_by_role("button", name="发送请求", exact=True).click()
            self.assertEqual(run.value.status, 200)
            return run.value.json()["steps"][0]["result"]

        result = send()
        self.assertEqual((result["status"], result["status_code"]), ("passed", 200))
        self.assertEqual([check["passed"] for check in result["assertions"]], [True, True])
        expect(self.page.locator('pre[aria-label="响应正文"]')).to_contain_text("示例物料")
        address.fill("http://127.0.0.1:8001/items/999999999")
        failed = send()
        self.assertEqual((failed["status"], failed["status_code"]), ("failed", 404))
        expect(self.page.get_by_role("region", name="响应结果")).to_contain_text("404")
        self.page.get_by_role("button", name="转 Bug 草稿", exact=True).click()
        dialog = self.page.get_by_role("dialog", name="失败一键转 Bug 草稿")
        dialog.get_by_label("指派处理人").fill("功能测试")
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/bug-drafts")) as bug:
            dialog.get_by_role("button", name="保存 Bug 草稿").click()
        self.assertIn(bug.value.status, (200, 201))
        self.assertEqual(bug.value.json()["assignee"], "功能测试")

    def test_api_editor_accepts_full_urls_and_fills_a_pasted_curl_request(self) -> None:
        self.member_sign_in()
        editor = self.open_workbench()
        address = editor.get_by_label("接口 URL 或路径")
        local = "http://127.0.0.1:8001/items/1"
        address.fill(local + "?include_details=true")
        address.press("Tab")
        expect(address).to_have_value(local)
        editor.get_by_role("button", name=re.compile(r"^Query")).click()
        expect(editor.get_by_label("参数名 1")).to_have_value("include_details")
        expect(editor.get_by_label("值 1", exact=True)).to_have_value("true")

        captured = f'curl "{local}" -H "X-Test-Label: clipboard"'
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/import")) as event:
            address.evaluate("""(field, text) => {
                const clipboardData = new DataTransfer();
                clipboardData.setData('text/plain', text);
                field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
            }""", captured)
        self.assertEqual(event.value.status, 200)
        editor.get_by_role("button", name=re.compile(r"^请求头")).click()
        expect(editor.get_by_label("请求头名 1")).to_have_value("x-test-label")
        editor.get_by_label("值 1", exact=True).fill("edited")
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/debug")) as run:
            editor.get_by_role("button", name="发送请求", exact=True).click()
        self.assertEqual(run.value.status, 200)
        self.assertEqual(json.loads(run.value.json()["steps"][0]["result"]["body"])["test_label"], "edited")

    def test_api_editor_imports_request_parts_and_adds_manual_fields(self) -> None:
        self.member_sign_in()
        editor = self.open_workbench()
        editor.get_by_label("请求方法").select_option("POST")
        editor.get_by_label("接口 URL 或路径").fill("http://127.0.0.1:8001/items")

        def paste(button: str, source: str) -> None:
            self.page.evaluate("""text => {
                Object.defineProperty(navigator, 'clipboard', {
                    configurable: true, value: {readText: async () => text},
                });
            }""", source)
            with self.page.expect_response(lambda response: response.request.method == "POST" and
                                           response.url.endswith("/api-tests/import")) as event:
                editor.get_by_role("button", name=button, exact=True).click()
            self.assertEqual(event.value.status, 200)

        editor.get_by_role("button", name=re.compile(r"^请求头")).click()
        paste("粘贴导入请求头", "Content-Type: application/json")
        expect(editor.get_by_label("请求头名 1")).to_have_value("content-type")
        editor.get_by_role("button", name="添加行", exact=True).click()
        editor.get_by_label("请求头名 2").fill("X-Test-Label")
        editor.get_by_label("值 2", exact=True).fill("added-locally")
        editor.get_by_role("checkbox", name="启用第 2 行").uncheck()

        editor.get_by_role("button", name=re.compile(r"^Body")).click()
        editor.get_by_title(re.compile("请求设置")).click()
        paste("粘贴请求体", '{name: "fixture"}')
        editor.get_by_title(re.compile("请求设置")).click()
        editor.get_by_role("button", name="+ 添加字段", exact=True).click()
        editor.get_by_label("JSON 字段名", exact=True).fill("count")
        editor.get_by_label("JSON 字段值", exact=True).fill("2")
        editor.get_by_role("button", name="加入请求体", exact=True).click()
        self.assertEqual(json.loads(editor.get_by_label("请求体", exact=True).input_value()), {"name": "fixture", "count": 2})
        editor.get_by_role("button", name=re.compile(r"^请求头")).click()
        expect(editor.get_by_label("值 2", exact=True)).to_have_value("added-locally")
        expect(editor.get_by_role("checkbox", name="启用第 2 行")).not_to_be_checked()

    def test_api_request_tabs_and_chain_run_from_the_workbench(self) -> None:
        self.member_sign_in()
        suffix = secrets.token_hex(4)
        project_name = "接口项目 " + suffix + "长名称" * 16
        module_name, flow_name = "下单模块 " + suffix, "物料流程 " + suffix
        first_name, next_name = "创建物料 " + suffix, "查询物料 " + suffix
        project = self.api_change("collections", {"name": project_name})
        module = self.api_change("folders", {"collection_id": project["id"], "name": module_name})
        place = {"collection_id": project["id"], "folder_id": module["id"]}
        flow = self.api_change("scenarios", {**place, "name": flow_name})
        self.api_change("cases", {**place, "flow_id": flow["id"], "name": first_name, "request": {
            "target_id": "local-demo", "method": "POST", "path": "/items",
            "json_body": {"name": "{{item_name}}"}, "pre_script": 'vars["item_name"] = "workbench-fixture"',
            "extract": [{"name": "item_id", "source": "json", "field": "$.id"}],
            "assertions": [{"kind": "status", "expected": 201}],
        }})
        self.api_change("cases", {**place, "name": next_name, "request": {
            "target_id": "local-demo", "method": "GET", "path": "/items/{{item_id}}",
            "assertions": [{"kind": "status", "expected": 200}],
        }})

        self.open_workbench(new_tab=False)
        tree = self.page.get_by_role("complementary", name="接口项目树")
        layout = self.page.evaluate("""() => {
            const top = document.querySelector('.api-workbench > .topbar').getBoundingClientRect();
            const tree = document.querySelector('.api-workbench .sidebar').getBoundingClientRect();
            const workspace = document.querySelector('.api-workbench .workspace').getBoundingClientRect();
            return [top.height, tree.left, tree.width, workspace.left - tree.right, tree.height === workspace.height];
        }""")
        self.assertEqual(layout, [54, 10, 300, 10, True])

        def resize(label, offset, initial, storage_key):
            separator = self.page.get_by_role("separator", name=label)
            separator.scroll_into_view_if_needed()
            box = separator.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + 36
            self.page.mouse.move(x, y)
            self.page.mouse.down()
            self.page.mouse.move(x + offset, y, steps=8)
            self.page.mouse.up()
            expect(separator).not_to_have_attribute("aria-valuenow", str(initial))
            width = separator.get_attribute("aria-valuenow")
            self.assertEqual(self.page.evaluate("key => localStorage.getItem(key)",
                                                "testfusion.api-workbench.split." + storage_key), width)
            separator.dblclick(position={"x": 4, "y": 36})
            expect(separator).to_have_attribute("aria-valuenow", str(initial))

        resize("调整项目树宽度", -80, 300, "tree")
        expect(tree.get_by_role("button", name=project_name + "变量池", exact=True)).to_be_visible()
        expect(tree.get_by_role("button", name="添加到 " + project_name, exact=True)).to_be_visible()

        tree.get_by_title(first_name, exact=True).click()
        expect(self.page.get_by_role("button", name=flow_name + " · Step 1")).to_be_visible()
        resize("调整请求配置区宽度", 60, 52, "request")
        self.page.get_by_role("button", name="切上下分栏").click()
        expect(self.page.get_by_role("separator", name="调整请求配置区宽度")).to_have_count(0)
        self.page.get_by_role("button", name="切左右分栏").click()

        detached = tree.get_by_title(next_name, exact=True).locator("..")
        destination = tree.get_by_title(flow_name, exact=True).locator("..")
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/tree/move")) as event:
            detached.drag_to(destination)
        self.assertEqual(event.value.status, 200)
        self.assertEqual(event.value.json()["node"]["flow_id"], flow["id"])
        self.page.reload()
        tree.get_by_title(flow_name, exact=True).click()
        steps = self.page.get_by_role("region", name="流程步骤编排")
        expect(steps.get_by_role("button", name=next_name, exact=True)).to_be_visible()
        resize("调节步骤编排与运行结果的宽度", -45, 54, "flow")
        steps.get_by_label("步骤 2 等待毫秒").fill("20")
        self.page.get_by_label("循环方式").select_option("count")
        self.page.get_by_label("轮数", exact=True).fill("2")
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/jobs")) as event:
            self.page.get_by_role("button", name="一键运行", exact=True).click()
        self.assertEqual(event.value.status, 202, event.value.text())
        job = event.value.json()
        progress = self.page.get_by_role("progressbar", name="接口执行进度")
        expect(progress).to_have_attribute("value", "4", timeout=20_000)
        path = USER_SITE + API_PREFIX + "/api-tests/jobs/" + str(job["id"])
        result = self.context.request.get(path + "?live=true").json()
        self.assertEqual(result["job"]["counts"], {"passed": 4})
        self.assertEqual(result["steps"][0]["live_extractions"][0]["name"], "item_id")
        self.assertGreaterEqual(result["steps"][1]["result"]["wait_ms"], 18)
        self.assertEqual(json.loads(result["steps"][1]["result"]["body"])["name"], "workbench-fixture")
        self.page.get_by_role("button", name=re.compile("全局变量池")).click()
        variables = self.page.get_by_role("dialog", name="变量池与参数化中心")
        variables.get_by_role("button", name="提取与临时变量", exact=True).click()
        expect(variables.get_by_text(re.compile(re.escape(flow_name)))).to_be_visible()
        variables.get_by_role("button", name="定位 ↗", exact=True).first.click()
        expect(self.page.get_by_role("button", name=flow_name + " · Step 1")).to_be_visible()

    def test_api_ai_action_uses_the_current_request_as_its_source(self) -> None:
        self.member_sign_in()
        editor = self.open_workbench()
        editor.get_by_label("接口名称", exact=True).fill("物料查询")
        editor.get_by_label("接口 URL 或路径").fill("http://127.0.0.1:8001/items/1")
        editor.get_by_role("button", name="AI 设计用例", exact=True).click()
        dialog = self.page.get_by_role("dialog", name="AI 分析中心")
        expect(dialog.get_by_role("link", name="配置模型")).to_be_visible()
        expect(dialog.get_by_label("接口 URL 或路径")).to_have_value("http://127.0.0.1:8001/items/1")
        dialog.get_by_role("button", name="接口文档", exact=True).click()
        expect(dialog.get_by_label("上传接口文档")).to_be_visible()

    def test_api_workbench_batch_records_dataset_rows_and_denies_other_accounts(self) -> None:
        self.member_sign_in()
        api = USER_SITE + API_PREFIX
        prefix = "batch-" + secrets.token_hex(5)
        project = self.api_change("collections", {"name": prefix})
        module = self.api_change("folders", {"name": prefix, "collection_id": project["id"]})
        place = {"collection_id": project["id"], "folder_id": module["id"]}
        flow = self.api_change("scenarios", {**place, "name": prefix})
        self.api_change("cases", {**place, "flow_id": flow["id"], "name": prefix + " create", "request": {
            "target_id": "local-demo", "method": "POST", "path": "/items",
            "json_body": {"name": "{{item_name}}"}, "assertions": [{"kind": "status", "expected": 201}],
            "extract": [{"name": "item_id", "source": "json", "field": "id"}],
        }})
        self.api_change("cases", {**place, "flow_id": flow["id"], "name": prefix + " read", "request": {
            "target_id": "local-demo", "method": "GET", "path": "/items/{{item_id}}",
            "assertions": [{"kind": "status", "expected": 200}],
        }})
        dataset = self.api_change("datasets", {"name": prefix, "scope_type": "module", "scope_id": module["id"],
                                               "rows": [{"item_name": "row-one"}, {"item_name": "row-two"}]})
        self.open_workbench(new_tab=False)
        self.page.get_by_label("执行环境", exact=True).select_option("reports")
        self.page.get_by_label("任务名称", exact=True).fill(prefix)
        self.page.get_by_label("执行来源", exact=True).select_option("scenario")
        self.page.get_by_label("业务流程", exact=True).select_option(str(flow["id"]))
        self.page.get_by_label("数据集", exact=True).select_option(str(dataset["id"]))
        with self.page.expect_response(lambda response: response.request.method == "POST" and
                                       response.url.endswith("/api-tests/jobs")) as event:
            self.page.get_by_role("button", name="提交批量任务").click()
        self.assertEqual(event.value.status, 202, event.value.text())
        job_path = api + "/api-tests/jobs/" + str(event.value.json()["id"])
        expect(self.page.get_by_role("progressbar", name="批量任务进度")).to_have_attribute("value", "4", timeout=20_000)
        report = self.context.request.get(job_path + "/report").json()
        self.assertEqual(report["job"]["counts"], {"passed": 4})
        observed = [(row["row_number"], row["step_number"], json.loads(row["result"]["body"])["name"]) for row in report["steps"]]
        self.assertEqual(observed, [(1, 1, "row-one"), (1, 2, "row-one"), (2, 1, "row-two"), (2, 2, "row-two")])
        with self.browser.new_context() as other:
            self.assertEqual(sign_in(other.new_page(), USER_SITE, self.admin[0], self.admin[2]), 200)
            self.assertEqual(other.request.get(job_path).status, 404)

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
