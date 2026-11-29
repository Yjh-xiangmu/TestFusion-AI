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
    ("接口测试", "/api-tests", 8),
    ("性能测试", "/performance", 9),
    ("Web UI 测试", "/web-ui", 10),
    ("APP 测试", "/mobile", 11),
    ("数据库测试", "/database-tests", 12),
    ("安全测试", "/security-tests", 12),
    ("场景编排", "/scenarios", 12),
    ("AI 智能中心", "/ai", 7),
    ("AI 模型配置", "/ai/models", 6),
    ("测试报告", "/reports", 5),
    ("团队管理", "/teams", 3),
    ("系统设置", "/settings", 2),
    ("个人中心", "/profile", 1),
)
ADMIN_ROUTES = (
    ("管理总览", "/overview", 1),
    ("用户与审核", "/users", 2),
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
            "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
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

    def verify_navigation(self, site: str, routes: tuple[tuple[str, str, int], ...]) -> None:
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
                if stage > 1:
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
        self.page.goto(ADMIN_SITE + "/overview")
        expect(self.page.get_by_role("heading", level=1, name="无管理权限", exact=True)).to_be_visible()
        denied = self.context.request.get(ADMIN_SITE + API_PREFIX + "/admin/overview")
        self.assertEqual(denied.status, 403)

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
        cookie = next(cookie for cookie in self.context.cookies(USER_SITE) if cookie["name"] == "testfusion_session")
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
