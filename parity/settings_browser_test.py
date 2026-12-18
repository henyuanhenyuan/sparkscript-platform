"""Exercise built settings pages with Playwright and local fixture responses.

Build the web app and set WORKBENCH_SETTINGS_BUILD to its output directory.
"""

import base64
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


ORIGIN = "http://workbench.test"
BUILD = os.getenv("WORKBENCH_SETTINGS_BUILD")
SETTINGS = "/settings/integrations/"
DOUYIN_CLI = "/api/douyin/cli"
BUYIN_SETUP = "/api/buyin/setup"
BUYIN_AUTHORIZATION = BUYIN_SETUP + "/authorization"
TINY_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
STAMP = "2026-12-04T09:00:00Z"


def connection(connection_id, name, kind="http", **changes):
    return {"id": connection_id, "name": name, "kind": kind,
            "baseUrl": "https://fixture.test/service", "model": "", "hasKey": False,
            "enabled": True, "configured": True, **changes}


def profile(mode, label, model, **changes):
    return {"mode": mode, "label": label, "model": model, "online": True,
            "baseUrl": "https://fixture.test/v1", "configured": True, "enabled": True,
            "models": [{"name": "chat-1"}, {"name": "chat-2"}], "apiKeySet": False,
            "message": "测试模型已就绪", **changes}


@unittest.skipUnless(BUILD, "set WORKBENCH_SETTINGS_BUILD to a built web directory")
class SettingsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = Path(BUILD).resolve()
        if not (cls.build / "index.html").is_file():
            raise RuntimeError(f"Web build is missing index.html: {cls.build}")
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        chromium = playwright.chromium
        edge = Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"
        executable = Path(chromium.executable_path)
        if not executable.is_file() and edge.is_file():
            executable = edge
        if not executable.is_file():
            raise unittest.SkipTest("No installed Chromium or Edge")
        cls.browser = chromium.launch(headless=True, executable_path=executable)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(2500)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.unknown = []
        self.requests = []
        self.authenticated = True
        self.role = "boss"
        self.permissions = ["*"]
        self.connections = {"api-chat": connection("api-chat", "测试 API 模型", "llm", model="chat-1")}
        self.mcp = {"example": {"id": "example", "name": "工具连接样例", "url": "https://fixture.test/mcp",
                                "note": "握手说明", "enabled": True, "tokenSet": True, "status": "online"}}
        self.douyin_status = {"installed": False, "loggedIn": False, "loginStatus": "idle"}
        self.buyin_authorization = {"supported": False, "authorized": False, "status": "idle",
                                    "taskId": None, "runId": None, "desktopAvailable": False,
                                    "configured": False, "message": ""}
        self.skills = {}
        self.users = {"actor": self.account("actor", "操作人", "boss"),
                      "boss": self.account("boss", "负责人", "boss")}
        self.memories = {}
        self.next_error = {}
        self.embedding_models = [{"name": "embed-1", "dimensions": 1024},
                                 {"name": "embed-2", "dimensions": 1024},
                                 {"name": "embed-small", "dimensions": 768}]
        self.model = {"mode": "test", "embeddingModel": "embed-1", "profiles": [
            profile("test", "本机模型（自动检测）", "chat-1"), profile("api", "兼容 API 模型", "chat-1")],
            "embedding": {"model": "embed-1", "baseUrl": "https://fixture.test/v1",
                          "models": self.embedding_models, "online": True, "dimensions": 1024,
                          "message": "检测完成"}}
        self.key_request = None
        self.pause_key = False

    @staticmethod
    def account(user_id, name, role):
        return {"id": user_id, "name": name, "roles": [role], "email": f"{user_id}@example.test",
                "isActive": True, "createdAt": STAMP, "lastLoginAt": None}

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.unknown, [])

    def route(self, route):
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        method = request.method
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            self.unknown.append(request.url)
            return route.abort()
        if path.startswith("/assets/"):
            return route.fulfill(path=self.build / path.removeprefix("/"))
        if not path.startswith("/api/"):
            return route.fulfill(path=self.build / "index.html")
        body = request.post_data_json if request.post_data else None
        self.requests.append((method, path, body))
        if failure := self.next_error.pop((method, path), None):
            status, message = failure
            return route.fulfill(status=status, json={"error": message})
        if path == "/api/session" and method in ("GET", "POST", "DELETE"):
            if method != "GET":
                self.authenticated = method == "POST"
            if not self.authenticated:
                return route.fulfill(json={"authenticated": False, "name": "", "isAdmin": False,
                                           "roles": [], "permissions": []})
            return route.fulfill(json={"authenticated": True, "name": "操作人", "isAdmin": self.role != "employee",
                                       "roles": [self.role], "permissions": self.permissions,
                                       "user": {"id": "actor", "email": "actor@example.test", "name": "操作人"}})
        if path == "/api/integrations" and method == "GET":
            return route.fulfill(json={"connections": list(self.connections.values())})
        if path == DOUYIN_CLI + "/status" and method == "GET":
            return route.fulfill(json=self.douyin_status)
        if path == BUYIN_AUTHORIZATION and method == "GET":
            return route.fulfill(json=self.buyin_authorization)
        if path == BUYIN_AUTHORIZATION and method == "POST":
            self.assertEqual(body, {})
            self.buyin_authorization.update(status="waiting", taskId="account-authorization", runId="2" * 32)
            return route.fulfill(json=self.buyin_authorization)
        if path == BUYIN_SETUP + "/frame" and method == "GET":
            self.assertEqual(parse_qs(url.query), {"taskId": ["account-authorization"], "runId": ["2" * 32]})
            return route.fulfill(content_type="image/png", body=base64.b64decode(TINY_PNG),
                                 headers={"X-Buyin-Frame-Region": "400,180,320,360"})
        if path == BUYIN_SETUP + "/input" and method == "POST":
            self.buyin_authorization.update(authorized=True, status="ready")
            return route.fulfill(json={"accepted": True})
        if path == "/api/integrations/api-chat/test" and method == "POST":
            return route.fulfill(json={"ok": False, "reachable": True, "statusCode": 405,
                                       "message": "服务返回 HTTP 405。"})
        if path.startswith("/api/integrations/"):
            connection_id = path.split("/")[3]
            if method == "PUT":
                old = self.connections.get(connection_id, {})
                same_target = all(old.get(key) == body[key] for key in ("baseUrl", "kind"))
                key_set = bool(body["apiKey"]) if "apiKey" in body else same_target and old.get("hasKey", False)
                saved = {key: value for key, value in body.items() if key != "apiKey"}
                row = self.connections[connection_id] = {"id": connection_id, "configured": True, "hasKey": key_set, **saved}
                return route.fulfill(json={"connection": row})
            if method == "DELETE":
                if connection_id == "api-chat":
                    self.connections[connection_id] = connection("api-chat", "测试 API 模型", "llm", configured=False)
                else:
                    del self.connections[connection_id]
                return route.fulfill(json={"deleted": True})
            if method == "POST" and path.endswith("/test"):
                return route.fulfill(json={"ok": False, "reachable": True, "statusCode": 405,
                                           "probeUnsupported": True, "message": "服务已响应，未提供 HEAD 探测方法。"})
        if path == "/api/mcp-servers" or path.startswith("/api/mcp-servers/"):
            return self.route_mcp(route, method, path, body)
        if path == "/api/skills" or path.startswith("/api/skills/"):
            return self.route_skills(route, method, path, body)
        if path == "/api/users" or path.startswith("/api/users/"):
            return self.route_users(route, method, path, body)
        if path == "/api/session/password" and method == "POST":
            return route.fulfill(json={"ok": True})
        if path == "/api/memories" or path.startswith("/api/memories/"):
            return self.route_memories(route, method, path, body, parse_qs(url.query))
        if path == "/api/knowledge" and method == "GET":
            return route.fulfill(json={"results": [{"id": "hit", "title": "索引命中的记忆",
                                                   "content": "向量命中", "hybridScore": 0.7}]})
        if path == "/api/knowledge/reindex" and method == "POST":
            return route.fulfill(json={"documents": 1, "embedded": 1})
        if path == "/api/libraries/memory/delete" and method == "POST":
            for item in body["items"]:
                self.assertEqual(item["revision"], self.memories[item["id"]]["revision"])
                del self.memories[item["id"]]
            return route.fulfill(json={"deleted": len(body["items"])})
        if path == "/api/research-model" and method == "GET":
            return route.fulfill(json=self.model)
        if path == "/api/research-model/api-key" and method == "PUT":
            if self.pause_key:
                self.key_request = route
                return
            self.model["mode"] = "api"
            self.model["profiles"][1]["apiKeySet"] = True
            return route.fulfill(json=self.model)
        if path == "/api/research-model/detect" and method == "POST":
            return route.fulfill(json=self.model["profiles"][0] | {"embeddingModels": self.embedding_models})
        if path == "/api/research-model" and method == "PUT":
            self.model["mode"] = body["mode"]
            self.model["profiles"][0]["model"] = body["model"]
            return route.fulfill(json=self.model)
        if path == "/api/model-settings" and method == "PUT":
            self.model["embeddingModel"] = self.model["embedding"]["model"] = body["embedModel"]
            return route.fulfill(json={"embedModel": body["embedModel"], "baseUrl": "https://fixture.test/v1",
                                       "available": {**self.model["profiles"][0], "embeddingModels": self.embedding_models}})
        self.unknown.append((method, path))
        return route.fulfill(status=500, json={"error": "测试未配置此请求"})

    def route_mcp(self, route, method, path, body):
        if method == "GET":
            return route.fulfill(json={"servers": list(self.mcp.values())})
        server_id = path.split("/")[3] if method != "POST" or path.endswith("/test") else "new-server"
        if path.endswith("/test"):
            server = self.mcp[server_id]
            server["status"] = "online" if server["enabled"] else "offline"
            return route.fulfill(json={"online": server["enabled"],
                                       "message": "已连接，发现 1 个工具。" if server["enabled"] else "握手未通过。"})
        if method == "DELETE":
            del self.mcp[server_id]
            return route.fulfill(json={"deleted": server_id})
        saved = self.mcp.setdefault(server_id, {"id": server_id, "tokenSet": False, "status": "unknown"})
        if "token" in body:
            saved.update(tokenSet=bool(body["token"]), status="unknown")
        saved.update({key: value for key, value in body.items() if key != "token"})
        return route.fulfill(json={"server": saved})

    def route_skills(self, route, method, path, body):
        if method == "GET":
            return route.fulfill(json={"skills": list(self.skills.values())})
        skill_id = path.rsplit("/", 1)[-1] if method != "POST" else "new-skill"
        if method == "DELETE":
            del self.skills[skill_id]
            return route.fulfill(json={"deleted": skill_id})
        old = self.skills.get(skill_id, {})
        saved = self.skills[skill_id] = {"id": skill_id, "revision": old.get("revision", 0) + 1,
                                        **{key: value for key, value in body.items() if key != "expectedRevision"}}
        return route.fulfill(json={"skill": saved})

    def route_users(self, route, method, path, body):
        if method == "GET":
            return route.fulfill(json={"users": list(self.users.values())})
        user_id = path.rsplit("/", 1)[-1] if method != "POST" else "new-user"
        if method == "DELETE":
            del self.users[user_id]
            return route.fulfill(json={"deleted": user_id})
        if method == "POST":
            user = self.account(user_id, body["name"], body["roles"][0])
            user["email"] = body["email"]
            self.users[user_id] = user
        else:
            user = self.users[user_id]
            user.update(name=body["name"], roles=body["roles"], isActive=body.get("is_active", True))
        return route.fulfill(json={"user": user})

    def route_memories(self, route, method, path, body, query):
        if method == "GET":
            status = query.get("status", ["active"])[0]
            return route.fulfill(json={"memories": [m for m in self.memories.values() if m["status"] == status]})
        if method == "POST":
            memory_id = "memory-" + str(len(self.memories) + 1)
            memory = self.memories[memory_id] = {"id": memory_id, "revision": 1, "status": "active", "authorName": "操作人",
                                                "createdAt": STAMP, "updatedAt": STAMP, **body}
            return route.fulfill(status=201, json={"memory": memory})
        memory = self.memories[path.rsplit("/", 1)[-1]]
        self.assertEqual(memory["revision"], body["expectedRevision"])
        memory.update(revision=memory["revision"] + 1, **{k: v for k, v in body.items() if k != "expectedRevision"})
        return route.fulfill(json={"memory": memory})

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def settings_section(self, heading):
        return self.page.locator("section.sheet").filter(
            has=self.page.get_by_role("heading", name=heading, level=2))

    def open_row(self, name):
        details = self.page.locator("details").filter(has=self.page.get_by_text(name, exact=True))
        if details.get_attribute("open") is None:
            details.locator("summary").click()
        return details

    def test_api_key_activation_disables_other_model_controls(self):
        self.pause_key = True
        self.page.goto(ORIGIN + SETTINGS + "model")
        self.page.get_by_label("API Key", exact=True).fill("fixture-key")
        self.page.get_by_label("可用对话模型").select_option("chat-2")
        self.page.get_by_label("可用嵌入模型").select_option("embed-2")
        with self.page.expect_request(lambda req: req.url.endswith("/api-key")):
            self.button("保存并启用").click()
        try:
            comment = "另一模型设置请求必须等待 API Key 验证完成"
            expect(self.button("切换模型"), comment).to_be_disabled(timeout=500)
            expect(self.button("切换嵌入模型"), comment).to_be_disabled(timeout=500)
            expect(self.button("重新检测全部"), comment).to_be_disabled(timeout=500)
        finally:
            self.model["mode"] = "api"
            self.model["profiles"][1]["apiKeySet"] = True
            self.key_request.fulfill(json=self.model)
        expect(self.page.get_by_text("API Key 已验证并启用 API 模型。")).to_be_visible()
        expect(self.page.get_by_label("API Key", exact=True)).to_have_value("")

    def test_http_models_405_is_shown_as_a_test_failure(self):
        self.page.goto(ORIGIN + SETTINGS + "http")
        self.page.get_by_text("测试 API 模型", exact=True).click()
        self.button("测试连接").click()
        expect(self.settings_section("接口连接").get_by_role("alert")).to_have_text("服务返回 HTTP 405。", timeout=750)

    def test_douyin_login_recovers_when_another_tab_completes_the_flow(self):
        now = datetime.now(timezone.utc)
        self.page.clock.install(time=now)
        self.page.clock.pause_at(now + timedelta(seconds=10))
        self.douyin_status = {
            "installed": True, "loggedIn": False, "loginStatus": "pending",
            "flowId": "1" * 32, "expiresAt": (now + timedelta(minutes=2)).isoformat(),
            "retryAfterSeconds": 2,
            "qrDataUrl": "data:image/png;base64," + TINY_PNG,
        }
        self.page.goto(ORIGIN + SETTINGS + "mcp")
        account = self.page.get_by_role("region", name="抖音账号")
        expect(account.get_by_role("img", name="抖音账号登录二维码")).to_be_visible()

        self.next_error[("POST", DOUYIN_CLI + "/login/complete")] = (404, "本次登录已更新，请刷新页面查看当前状态。")
        self.douyin_status = {"installed": True, "loggedIn": True, "loginStatus": "idle"}
        self.page.clock.fast_forward(2_000)

        expect(account.get_by_text("已登录", exact=True)).to_be_visible()
        expect(account.get_by_role("alert")).to_have_count(0)
        expect(account.get_by_role("button", name="刷新状态")).to_be_enabled()

    def test_buyin_qr_resumes_in_the_dialog_and_closes_after_verified_login(self):
        self.authenticated = False
        self.buyin_authorization["supported"] = True
        self.page.add_init_script("window.addEventListener('buyin:authorized', () => window.buyinAuthorized = true)")
        self.page.goto(ORIGIN + SETTINGS + "http")
        self.page.get_by_label("邮箱").fill("actor@example.test")
        self.page.get_by_label("密码").fill("synthetic-password")
        self.button("登录").click()

        dialog = self.page.get_by_role("dialog", name="百应扫码授权")
        preview = dialog.get_by_role("button", name="操作百应扫码页面")
        expect(preview).to_be_enabled()
        self.page.reload()
        expect(preview).to_be_enabled()
        dialog.get_by_role("button", name="稍后授权").click()
        self.page.get_by_role("link", name="Skill 管理").click()
        self.page.reload()
        expect(self.page.get_by_role("heading", name="Skill 管理")).to_be_visible()
        expect(dialog).to_have_count(0)

        self.page.set_viewport_size({"width": 390, "height": 720})
        self.page.evaluate("window.dispatchEvent(new Event('buyin:authorize'))")
        expect(preview).to_be_enabled()
        self.assertLess(dialog.bounding_box()["width"], 390)
        frame = preview.bounding_box()
        with self.page.expect_request(lambda request: request.url.endswith(BUYIN_SETUP + "/input")) as command:
            preview.click(position={"x": frame["width"] / 2, "y": frame["height"] / 2})
        data = command.value.post_data_json
        self.assertEqual((data["taskId"], data["runId"]), ("account-authorization", "2" * 32))
        self.assertAlmostEqual(data["command"]["x"], 560, delta=2)
        self.assertAlmostEqual(data["command"]["y"], 360, delta=2)
        expect(dialog).to_have_count(0)
        self.assertTrue(self.page.evaluate("window.buyinAuthorized === true"))
        with self.page.expect_response(lambda response: response.url.endswith(BUYIN_AUTHORIZATION)):
            self.page.reload()
        expect(dialog).to_have_count(0)
        self.assertEqual(sum((method, path) == ("POST", BUYIN_AUTHORIZATION) for method, path, _ in self.requests), 1)

    def test_mcp_token_can_be_removed_without_changing_url(self):
        self.page.goto(ORIGIN + SETTINGS + "mcp")
        self.page.get_by_text("工具连接样例", exact=True).click()
        self.button("编辑").click()
        self.page.get_by_label("清除已保存的令牌").check(timeout=750)
        with self.page.expect_request(lambda req: req.method == "PATCH") as saved:
            self.button("保存").click()
        self.assertEqual(saved.value.post_data_json["token"], "")
        self.assertEqual(self.mcp["example"]["url"], "https://fixture.test/mcp")

    def test_http_retry_create_edit_probe_clear_delete_and_reset(self):
        self.next_error[("GET", "/api/integrations")] = (503, "接口暂时不可用")
        self.page.goto(ORIGIN + SETTINGS + "http")
        connections = self.settings_section("接口连接")
        expect(connections.get_by_role("alert")).to_contain_text("接口暂时不可用")
        connections.get_by_role("button", name="重试").click()
        self.button("添加接口").click()
        self.page.get_by_label("连接标识").fill("fixture-http")
        self.page.get_by_label("显示名称").fill("测试连接样例")
        self.page.get_by_label("服务根地址").fill("https://fixture.test/stage")
        self.page.get_by_label("API 密钥（服务需要时填写）").fill("synthetic-http-key")
        self.button("保存连接").click()
        row = self.open_row("测试连接样例")
        expect(row.get_by_text("已配置密钥")).to_be_visible()
        row.get_by_role("button", name="测试连接").click()
        neutral = connections.get_by_role("status").filter(has_text="未提供 HEAD 探测方法")
        expect(neutral).to_have_class("hint")
        row.get_by_role("button", name="编辑", exact=True).click()
        self.page.get_by_label("清除已保存的密钥").check()
        self.page.get_by_label("启用此连接").uncheck()
        self.button("保存连接").click()
        expect(self.page.locator(".editor")).to_have_count(0)
        row = self.open_row("测试连接样例")
        expect(row.get_by_text("未配置密钥")).to_be_visible()
        expect(row.get_by_text("已停用")).to_be_visible()
        expect(row.get_by_role("button", name="测试连接")).to_be_disabled()
        row.get_by_role("button", name="删除", exact=True).click()
        self.button("取消").click()
        row.get_by_role("button", name="删除", exact=True).click()
        self.button("确认").click()
        expect(self.page.get_by_text("接口配置已删除。")).to_be_visible()
        self.open_row("测试 API 模型").get_by_role("button", name="恢复部署默认值").click()
        self.button("确认").click()
        expect(self.page.get_by_text("部署默认", exact=True)).to_be_visible()

    def test_mcp_create_test_edit_disable_failed_probe_and_delete(self):
        self.page.goto(ORIGIN + SETTINGS + "mcp")
        self.button("添加服务").click()
        self.page.get_by_label("名称", exact=True).fill("临时工具服务")
        self.page.get_by_label("服务地址", exact=True).fill("https://fixture.test/custom-mcp")
        self.page.get_by_label("说明", exact=True).fill("测试说明")
        self.page.get_by_label("访问令牌", exact=False).fill("synthetic-mcp-key")
        self.button("保存").click()
        row = self.open_row("临时工具服务")
        row.get_by_role("button", name="测试连接").click()
        expect(self.page.get_by_text("临时工具服务 · 已连接，发现 1 个工具。")).to_be_visible()
        expect(row.get_by_text("连接正常 · 已配置令牌")).to_be_visible()
        row.get_by_role("button", name="编辑", exact=True).click()
        self.page.get_by_label("名称", exact=True).fill("修改工具服务")
        self.page.get_by_label("启用", exact=True).uncheck()
        self.button("保存").click()
        row = self.open_row("修改工具服务")
        expect(row.get_by_text("停用", exact=True)).to_be_visible()
        row.get_by_role("button", name="测试连接").click()
        expect(self.settings_section("工具服务").get_by_role("alert")).to_have_text("修改工具服务 · 握手未通过。")
        self.open_row("修改工具服务").get_by_role("button", name="删除", exact=True).click()
        self.button("确认删除").click()
        expect(self.page.get_by_text("修改工具服务", exact=True)).to_have_count(0)
        expect(self.page.get_by_text("工具连接样例", exact=True)).to_be_visible()

    def test_skill_create_edit_conflict_toggle_delete_and_read_only(self):
        self.page.goto(ORIGIN + SETTINGS + "skills")
        self.button("添加 Skill").click()
        self.page.get_by_label("名称", exact=True).fill("临时 Skill")
        self.page.get_by_label("执行指令").fill("保留原有镜头格式")
        self.button("保存").click()
        row = self.open_row("临时 Skill")
        expect(row.get_by_text("保留原有镜头格式")).to_be_visible()
        row.get_by_role("button", name="编辑", exact=True).click()
        self.page.get_by_label("说明", exact=True).fill("仅作测试")
        self.page.get_by_label("启用", exact=True).uncheck()
        self.next_error[("PATCH", "/api/skills/new-skill")] = (409, "Skill 已更新，请刷新后重试。")
        self.button("保存").click()
        expect(self.page.get_by_role("alert")).to_contain_text("Skill 已更新")
        expect(self.page.get_by_label("说明", exact=True)).to_have_value("仅作测试")
        self.button("保存").click()
        expect(self.page.locator(".editor")).to_have_count(0)
        expect(self.open_row("临时 Skill").get_by_text("停用", exact=True)).to_be_visible()
        self.assertEqual(self.skills["new-skill"]["revision"], 2)
        self.role, self.permissions = "root", ["skill.read"]
        self.page.reload()
        row = self.open_row("临时 Skill")
        expect(row.get_by_role("button", name="编辑", exact=True)).to_have_count(0)
        expect(self.button("添加 Skill")).to_have_count(0)
        expect(self.page.get_by_role("link", name="模型设置")).to_have_count(0)
        self.role, self.permissions = "boss", ["*"]
        self.page.reload()
        self.open_row("临时 Skill").get_by_role("button", name="删除", exact=True).click()
        self.button("确认删除").click()
        expect(self.page.get_by_text("还没有团队 Skill")).to_be_visible()

    def test_local_and_embedding_detection_switch_and_saved_key_resume(self):
        self.page.goto(ORIGIN + SETTINGS + "model")
        self.button("重新检测全部").click()
        local = self.page.locator(".model-card").filter(has_text="本机模型（自动检测）")
        embedding = self.page.locator(".model-embedding")
        for panel in (local, embedding):
            with self.page.expect_request(lambda req: req.url.endswith("/detect")) as detected:
                panel.get_by_role("button", name="重新检测", exact=True).click()
            self.assertEqual(detected.value.post_data_json, {"mode": "test"})
        expect(self.page.get_by_role("option", name="embed-small · 768 维（不兼容）")).to_be_disabled()
        self.page.get_by_label("可用对话模型").select_option("chat-2")
        self.button("切换模型").click()
        expect(local.get_by_text("已选模型：chat-2")).to_be_visible()
        reads = sum(method == "GET" and path == "/api/research-model" for method, path, _ in self.requests)
        self.page.get_by_label("可用嵌入模型").select_option("embed-2")
        self.button("切换嵌入模型").click()
        expect(embedding.get_by_text("已选模型：embed-2")).to_be_visible()
        self.assertEqual(sum(method == "GET" and path == "/api/research-model" for method, path, _ in self.requests), reads)
        self.next_error[("PUT", "/api/research-model/api-key")] = (503, "接口鉴权失败，请检查 API Key。")
        key = self.page.get_by_label("API Key", exact=True)
        api_card = self.page.locator("article.model-card").filter(has=key)
        key.fill("wrong-fixture-key")
        self.button("保存并启用").click()
        expect(api_card.get_by_role("alert")).to_contain_text("接口鉴权失败")
        expect(local.get_by_text("当前使用")).to_be_visible()
        key.fill("fixture-key")
        expect(api_card.get_by_role("alert")).to_have_count(0)
        self.button("保存并启用").click()
        expect(self.page.get_by_text("API Key 已验证并启用 API 模型。")).to_be_visible()
        self.button("切换模型").click()
        expect(local.get_by_text("当前使用")).to_be_visible()
        with self.page.expect_request(lambda req: req.url.endswith("/api-key")) as reactivated:
            self.button("保存并启用").click()
        self.assertEqual(reactivated.value.post_data_json, {"apiKey": ""})
        self.page.reload()
        expect(embedding.get_by_text("已选模型：embed-2")).to_be_visible()

    def test_root_account_controls_and_password_error(self):
        self.role = "root"
        self.users["actor"]["roles"] = ["root"]
        self.page.goto(ORIGIN + "/settings/accounts")
        boss = self.page.get_by_role("row").filter(has_text="负责人")
        expect(boss.get_by_text("只读")).to_be_visible()
        expect(boss.get_by_role("button", name="删除")).to_have_count(0)
        self.button("添加成员").click()
        expect(self.page.get_by_role("option", name="BOSS", exact=True)).to_have_count(0)
        self.page.get_by_label("姓名").fill("临时成员")
        self.page.get_by_label("邮箱").fill("synthetic@example.test")
        self.page.get_by_label("初始密码", exact=False).fill("synthetic-password")
        self.button("保存成员").click()
        member = self.page.get_by_role("row").filter(has_text="临时成员")
        expect(member.get_by_text("已启用")).to_be_visible()
        member.get_by_role("button", name="编辑", exact=True).click()
        self.page.get_by_label("账号角色").select_option("root")
        self.page.get_by_label("重置密码", exact=False).fill("synthetic-reset-password")
        self.page.get_by_label("允许登录").uncheck()
        self.button("保存成员").click()
        expect(member.get_by_text("已停用")).to_be_visible()
        expect(member.get_by_text("ROOT", exact=True)).to_be_visible()
        member.get_by_role("button", name="编辑", exact=True).click()
        self.page.get_by_label("允许登录").check()
        self.button("保存成员").click()
        expect(member.get_by_text("已启用")).to_be_visible()
        self.button("修改我的密码").click()
        self.page.get_by_label("当前密码", exact=True).fill("wrong-synthetic-password")
        self.page.get_by_label("新密码", exact=False).fill("next-synthetic-password")
        self.next_error[("POST", "/api/session/password")] = (400, "当前密码不正确。")
        self.button("更新密码").click()
        expect(self.page.get_by_role("alert")).to_contain_text("当前密码不正确")
        self.page.get_by_label("当前密码", exact=True).fill("current-synthetic-password")
        self.button("更新密码").click()
        expect(self.page.get_by_text("密码已更新。")).to_be_visible()
        member.get_by_role("button", name="删除", exact=True).click()
        self.button("确认删除").click()
        expect(self.page.get_by_text("账号已删除。")).to_be_visible()
        expect(member).to_have_count(0)

    def test_employee_cannot_open_account_and_interface_settings(self):
        self.role = "employee"
        for path, title in (("/settings/accounts", "账号管理"), (SETTINGS + "mcp", "MCP 连接")):
            self.page.goto(ORIGIN + path)
            expect(self.page.get_by_text("当前角色无权访问此页")).to_be_visible()
            expect(self.page.get_by_role("heading", name=title, exact=True)).to_have_count(0)
        self.assertTrue(all(path == "/api/session" for _, path, _ in self.requests))

    def test_memory_scope_edit_search_index_archive_restore_and_delete(self):
        self.page.goto(ORIGIN + "/settings/memory")
        self.button("新增记忆").click()
        self.page.get_by_label("标题").fill("临时拍摄记忆")
        self.page.get_by_label("适用范围").select_option("product")
        self.page.get_by_label("商品名称").fill("测试商品")
        self.page.get_by_label("记忆内容").fill("镜头展示细节")
        self.button("保存").click()
        row = self.open_row("临时拍摄记忆")
        expect(row.get_by_text("指定商品 · 测试商品")).to_be_visible()
        row.get_by_role("button", name="编辑", exact=True).click()
        expect(self.page.get_by_label("适用范围")).to_be_disabled()
        self.page.get_by_label("记忆内容").fill("先给布料细节")
        self.button("保存").click()
        expect(self.page.get_by_text("先给布料细节", exact=True)).to_have_count(1)
        expect(self.open_row("临时拍摄记忆").get_by_text("先给布料细节", exact=True)).to_be_visible()
        search = self.page.get_by_label("搜索资料")
        search.fill("暂不存在")
        expect(self.page.get_by_text("没有匹配的资料", exact=True)).to_be_visible()
        self.button("语义检索").click()
        expect(self.page.get_by_text("索引命中的记忆", exact=True)).to_be_visible()
        self.button("返回关键词结果").click()
        search.clear()
        self.button("重建索引").click()
        expect(self.page.get_by_text("已处理 1 份资料，更新 1 个向量。")).to_be_visible()
        self.open_row("临时拍摄记忆").get_by_role("button", name="归档", exact=True).click()
        expect(self.page.get_by_text("暂无资料")).to_be_visible()
        state = self.page.get_by_label("归档状态")
        state.select_option("archived")
        self.open_row("临时拍摄记忆").get_by_role("button", name="恢复", exact=True).click()
        expect(self.page.get_by_text("暂无资料")).to_be_visible()
        state.select_option("active")
        expect(self.page.get_by_text("临时拍摄记忆", exact=True)).to_be_visible()
        self.page.get_by_label("全选当前结果").check()
        self.button("删除所选（1）").click()
        self.page.get_by_role("dialog").get_by_role("button", name="取消").click()
        expect(self.page.get_by_text("临时拍摄记忆", exact=True)).to_be_visible()
        self.button("删除 临时拍摄记忆").click()
        self.page.get_by_role("dialog").get_by_role("button", name="确认删除").click()
        expect(self.page.get_by_role("status").filter(has_text="已删除 1 条资料")).to_be_visible()
        expect(self.page.get_by_text("暂无资料")).to_be_visible()
