"""Verify the public workbench's official CLI adapter without account data."""

import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "services/mcp/douyin_open_cli_mcp.py"
adapter = None
if SCRIPT.is_file():
    spec = importlib.util.spec_from_file_location("douyin_open_cli_mcp", SCRIPT)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)


class CliAdapterTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(adapter, "The official CLI MCP adapter is not implemented")

    def test_video_id_cannot_inject_options_or_shell_commands(self):
        with patch.object(adapter.subprocess, "run") as run:
            for value in ["--help", "123;id", "1\n2", "0", "", "１２３"]:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    adapter.douyin_official_video_text(value)
            run.assert_not_called()

    def test_video_id_keeps_full_integer_precision(self):
        video_id = "7456789012345678901"
        result = subprocess.CompletedProcess([], 0, '{"ok":true,"data":{}}', "")
        with patch.object(adapter.subprocess, "run", return_value=result) as run:
            adapter.douyin_official_video_text(video_id)
        args, kwargs = run.call_args
        self.assertEqual(args[0][-4:], ["video", "text", "--data", "-"])
        self.assertEqual(json.loads(kwargs["input"]), {"item_id": video_id})
        self.assertFalse(kwargs.get("shell", False))

    def test_counts_are_bounded_before_running_cli(self):
        with patch.object(adapter.subprocess, "run") as run:
            for value in [0, 31, -1, True, 1.5]:
                for function in [adapter.douyin_official_my_videos, adapter.douyin_official_favorites]:
                    with self.subTest(value=value), self.assertRaises(ValueError):
                        function(count=value)
            run.assert_not_called()

    def test_credentials_are_removed_recursively(self):
        data = {"access_token": "do-not-return", "data": [{"RefreshToken": "hidden", "text": "real evidence"}], "error": {"LogID": "trace"}}
        safe = adapter.redact(data)
        self.assertNotIn("do-not-return", json.dumps(safe))
        self.assertNotIn("hidden", json.dumps(safe))
        self.assertEqual(safe["data"][0]["text"], "real evidence")
        self.assertEqual(safe["error"]["LogID"], "trace")

    def test_cli_failure_keeps_business_error_and_trace(self):
        payload = {"ok": False, "error": {"code": "AUTH_REQUIRED", "log_id": "trace"}, "data": {"reason": "scope_insufficient"}}
        result = subprocess.CompletedProcess([], 1, json.dumps(payload), "sensitive stderr")
        with patch.object(adapter.subprocess, "run", return_value=result):
            self.assertEqual(adapter.douyin_official_favorites(), payload)

    def test_invalid_output_does_not_expose_process_output(self):
        result = subprocess.CompletedProcess([], 1, "secret output", "sensitive stderr")
        with patch.object(adapter.subprocess, "run", return_value=result):
            data = adapter.douyin_official_favorites()
        self.assertFalse(data["ok"])
        self.assertNotIn("secret", json.dumps(data))
        self.assertNotIn("sensitive", json.dumps(data))

    def test_timeouts_do_not_trigger_a_second_request(self):
        with patch.object(adapter.subprocess, "run", side_effect=subprocess.TimeoutExpired("cli", 90)) as run:
            data = adapter.douyin_official_favorites()
        self.assertFalse(data["ok"])
        self.assertEqual(run.call_count, 1)


class BearerProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthorized_request_does_not_reach_tools(self):
        self.assertIsNotNone(adapter, "The official CLI MCP adapter is not implemented")
        reached = []
        messages = []

        async def inner(scope, receive, send):
            reached.append(True)

        async def send(message):
            messages.append(message)

        protected = adapter.BearerProtection(inner, "private-service-token")
        await protected({"type": "http", "headers": []}, None, send)
        self.assertFalse(reached)
        self.assertEqual(messages[0]["status"], 401)
        await protected({"type": "http", "headers": [(b"authorization", b"Bearer wrong")]}, None, send)
        self.assertFalse(reached)
        await protected({"type": "http", "headers": [(b"authorization", b"Bearer private-service-token")]}, None, send)
        self.assertEqual(reached, [True])


if __name__ == "__main__":
    unittest.main()
