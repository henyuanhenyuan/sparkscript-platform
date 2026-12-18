"""Web login protects short-lived QR codes and preserves the existing account."""

import base64
from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
try:
    login = importlib.import_module("app.core.douyin_cli_login")
except ModuleNotFoundError as exc:
    if exc.name != "app.core.douyin_cli_login":
        raise
    login = None

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class WebLoginTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(login, "Frontend QR login is not implemented")
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(login.os.environ, {"DOUYIN_CLI_STATE_DIR": str(self.folder / "state")}))
        self.enterContext(patch.object(login, "binary", return_value=Path(sys.executable)))
        self.enterContext(patch.object(login.tempfile, "gettempdir", return_value=str(self.folder)))
        self.qr = self.folder / "douyin-login-123.png"
        self.qr.write_bytes(PNG)
        self.expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()

    def reply(self, args):
        if args == ["auth", "status"]:
            return {"ok": True, "data": {"logged_in": True, "credential_status": "valid", "open_id": "account123456789", "access_token": "never-return"}}
        return {"ok": True, "data": {"status": "pending", "qr_image_path": str(self.qr), "expires_at": self.expires, "retry_after_seconds": 2, "refresh_token": "never-return"}}

    def test_status_never_starts_or_replaces_a_login(self):
        with patch.object(login, "execute", side_effect=self.reply) as execute:
            state = login.status("admin")
        self.assertTrue(state["loggedIn"])
        self.assertNotIn("never-return", str(state))
        self.assertNotIn("account123456789", str(state))
        self.assertEqual(execute.call_args.args[0], ["auth", "status"])
        self.assertEqual(execute.call_count, 1)

    def test_explicit_relogin_uses_force_and_embeds_real_png(self):
        with patch.object(login, "execute", side_effect=self.reply) as execute:
            state = login.begin("admin", force=True)
        self.assertEqual(state["loginStatus"], "pending")
        self.assertEqual(base64.b64decode(state["qrDataUrl"].split(",", 1)[1]), PNG)
        self.assertTrue(state["flowId"])
        self.assertIn(["auth", "login", "--begin", "--force"], [call.args[0] for call in execute.call_args_list])
        self.assertNotIn("never-return", str(state))
        self.assertNotIn("qr_image_path", state)
        self.assertNotIn("logout", str(execute.call_args_list))

    def test_other_admin_cannot_read_or_complete_the_qr(self):
        with patch.object(login, "execute", side_effect=self.reply):
            state = login.begin("owner")
            other = login.status("other")
            self.assertTrue(other["loginBusy"])
            self.assertNotIn("qrDataUrl", other)
            self.assertNotIn("flowId", other)
            with self.assertRaises(login.ApiError) as error:
                login.complete("other", state["flowId"])
            self.assertEqual(error.exception.status, 404)

    def test_refresh_reuses_the_same_active_flow(self):
        with patch.object(login, "execute", side_effect=self.reply) as execute:
            first = login.begin("owner")
            second = login.begin("owner")
            restored = login.status("owner")
        self.assertEqual(first["flowId"], second["flowId"])
        self.assertEqual(first["qrDataUrl"], restored["qrDataUrl"])
        self.assertEqual(sum("--begin" in call.args[0] for call in execute.call_args_list), 1)

    def test_success_clears_the_pending_qr_without_logging_out(self):
        with patch.object(login, "execute", side_effect=self.reply):
            first = login.begin("owner")
        def replies(args):
            return {"ok": True, "data": {"status": "success", "logged_in": True}} if "--complete" in args else self.reply(args)
        with patch.object(login, "execute", side_effect=replies):
            result = login.complete("owner", first["flowId"])
            restored = login.status("owner")
        self.assertTrue(result["loggedIn"])
        self.assertEqual(result["loginStatus"], "success")
        self.assertNotIn("qrDataUrl", result)
        self.assertNotIn("flowId", restored)

    def test_expired_qr_is_never_returned_or_polled(self):
        self.expires = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        with patch.object(login, "execute", side_effect=self.reply):
            first = login.begin("owner")
        self.assertEqual(first["loginStatus"], "expired")
        self.assertNotIn("qrDataUrl", first)
        with patch.object(login, "execute") as execute, self.assertRaises(login.ApiError) as error:
            login.complete("owner", first["flowId"])
        self.assertEqual(error.exception.status, 410)
        execute.assert_not_called()

    def test_arbitrary_files_are_not_served_as_qr_images(self):
        outside = self.folder / "credentials.json"
        outside.write_bytes(PNG)
        def replies(args):
            value = self.reply(args)
            if "--begin" in args:
                value["data"]["qr_image_path"] = str(outside)
            return value
        with patch.object(login, "execute", side_effect=replies), self.assertRaises(login.ApiError):
            login.begin("owner")

    def test_stale_flow_id_cannot_confirm_a_new_login(self):
        with patch.object(login, "execute", side_effect=self.reply):
            first = login.begin("owner")
            second = login.begin("owner", force=True)
        self.assertNotEqual(first["flowId"], second["flowId"])
        with patch.object(login, "execute") as execute, self.assertRaises(login.ApiError):
            login.complete("owner", first["flowId"])
        execute.assert_not_called()


class LoginRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from app.api import douyin
        from app.core.auth import CurrentUser
        self.routes = douyin
        self.actor = CurrentUser("admin", "admin@example.test", "管理员", ["root"])
        self.user = self.enterContext(patch.object(douyin.auth, "require_user", AsyncMock(return_value=self.actor)))
        self.allowed = self.enterContext(patch.object(douyin.rbac, "allowed", AsyncMock(return_value=True)))
        self.state = self.enterContext(patch.object(douyin.douyin_cli_login, "status", return_value={"installed": True, "loggedIn": False, "qrDataUrl": "data:image/png;base64,private"}))
        self.begin = self.enterContext(patch.object(douyin.douyin_cli_login, "begin", return_value={"loginStatus": "pending"}))
        self.complete = self.enterContext(patch.object(douyin.douyin_cli_login, "complete", return_value={"loginStatus": "pending"}))
        app = FastAPI()
        app.include_router(douyin.router, prefix="/api")
        @app.exception_handler(douyin.ApiError)
        async def error(_, exception):
            return JSONResponse({"error": exception.message}, status_code=exception.status)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://studio.test", headers={"Origin": "https://studio.test"}))

    async def test_qr_and_status_are_not_cached(self):
        response = await self.client.get("/api/douyin/cli/status")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.state.assert_called_once_with("admin")

    async def test_anonymous_users_cannot_read_the_qr(self):
        self.user.side_effect = self.routes.ApiError(401, "请先登录。")
        response = await self.client.get("/api/douyin/cli/status")
        self.assertEqual(response.status_code, 401)
        self.state.assert_not_called()

    async def test_employees_cannot_start_account_authorization(self):
        self.allowed.return_value = False
        response = await self.client.post("/api/douyin/cli/login", json={"force": True})
        self.assertEqual(response.status_code, 403)
        self.begin.assert_not_called()

    async def test_cross_origin_requests_cannot_generate_codes(self):
        response = await self.client.post("/api/douyin/cli/login", json={"force": True}, headers={"Origin": "https://other.test"})
        self.assertEqual(response.status_code, 403)
        self.begin.assert_not_called()

    async def test_user_supplied_paths_and_options_are_rejected(self):
        for body in [{"force": "true"}, {"path": "/etc/passwd"}, {"force": True, "args": "--debug-unsafe"}]:
            response = await self.client.post("/api/douyin/cli/login", json=body)
            self.assertEqual(response.status_code, 400)
        self.begin.assert_not_called()

    async def test_new_codes_require_an_explicit_user_action(self):
        response = await self.client.post("/api/douyin/cli/login", json={"force": True})
        self.assertEqual(response.status_code, 200)
        self.begin.assert_called_once_with("admin", True)

    async def test_completion_uses_the_authenticated_operator(self):
        flow = "a" * 32
        response = await self.client.post("/api/douyin/cli/login/complete", json={"flowId": flow})
        self.assertEqual(response.status_code, 200)
        self.complete.assert_called_once_with("admin", flow)


if __name__ == "__main__":
    unittest.main()
