#!/usr/bin/env python3
"""Expose the installed official Douyin CLI through the workbench's MCP registry."""

import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import threading

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
import uvicorn


_CLI_LOCK = threading.Lock()
_PRIVATE_FIELDS = {
    "token", "accesstoken", "refreshtoken", "privatekey", "clientsecret",
    "authorization", "cookie", "cookies", "sessionkey",
}
mcp = MCPServer(
    "douyin-open-cli",
    title="抖音官方 CLI",
    instructions=(
        "使用服务器已扫码授权的抖音官方 CLI 查询登录状态、自己的作品、收藏和作品文本。"
        "先检查授权状态；作品 ID 必须来自用户或真实查询结果，保留字符串精度。"
        "按实际接口响应说明结果，保留错误和 LogID。收藏不等于点赞。"
        "当前安装版本没有关键词视频搜索命令，也不提供百应成交数据。"
        "需要重新授权时，请管理员在工作台「设置→接口」的「抖音账号」区域扫码登录。"
    ),
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)


def redact(value):
    """Keep business responses and trace IDs while excluding credential fields."""
    if isinstance(value, dict):
        return {
            key: redact(item)
            for key, item in value.items()
            if re.sub(r"[^a-z0-9]", "", str(key).lower()) not in _PRIVATE_FIELDS
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def _failure(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


def _invoke(arguments, data=None):
    binary = os.environ.get("DOUYIN_OPEN_CLI_BIN") or str(Path.home() / ".local/bin/douyin-open-cli")
    environment = {key: value for key, value in os.environ.items() if key != "DOUYIN_CLI_MCP_TOKEN"}
    try:
        # CLI reads may refresh credentials; serialize them within this service.
        with _CLI_LOCK:
            process = subprocess.run(
                [binary, *arguments],
                input=json.dumps(data, ensure_ascii=False) if data is not None else None,
                capture_output=True, encoding="utf-8", errors="replace",
                timeout=90, env=environment,
            )
    except subprocess.TimeoutExpired:
        return _failure("CLI_TIMEOUT", "抖音接口响应超时，请稍后重试。")
    except OSError:
        return _failure("CLI_UNAVAILABLE", "无法运行抖音官方 CLI，请管理员检查安装。")
    try:
        if len(process.stdout) > 4_000_000:
            raise ValueError("oversized output")
        payload = json.loads(process.stdout)
        if not isinstance(payload, dict) or type(payload.get("ok")) is not bool:
            raise ValueError("invalid result")
    except ValueError:
        return _failure("CLI_INVALID_RESPONSE", "抖音官方 CLI 未返回可识别的结果。")
    if process.returncode and payload["ok"]:
        return _failure("CLI_FAILED", "抖音官方 CLI 未正常完成，请管理员检查服务。")
    return redact(payload)


def _page(command, count, min_time, max_time):
    if type(count) is not int or not 1 <= count <= 30:
        raise ValueError("每次查询数量应在 1 至 30 之间。")
    if any(type(value) is not int or not 0 <= value <= 9223372036854775807 for value in [min_time, max_time]):
        raise ValueError("时间必须是有效的非负整数时间戳。")
    if max_time and max_time <= min_time:
        raise ValueError("结束时间必须晚于开始时间。")
    args = [*command, "--count", str(count)]
    if min_time:
        args.extend(["--min-time", str(min_time)])
    if max_time:
        args.extend(["--max-time", str(max_time)])
    return _invoke(args)


@mcp.tool(description="检查服务器上的抖音官方授权是否有效，不返回令牌。", annotations=READ_ONLY)
def douyin_official_status() -> dict:
    return _invoke(["auth", "status"])


@mcp.tool(description="查询已授权账号自己的作品，每次 1 至 30 条；时间参数单位为 Unix 毫秒。", annotations=READ_ONLY)
def douyin_official_my_videos(count: int = 10, min_time: int = 0, max_time: int = 0) -> dict:
    return _page(["video", "list"], count, min_time, max_time)


@mcp.tool(description="查询已授权账号收藏的作品，每次 1 至 30 条；时间参数单位为 Unix 微秒。收藏不是点赞。", annotations=READ_ONLY)
def douyin_official_favorites(count: int = 10, min_time: int = 0, max_time: int = 0) -> dict:
    return _page(["user", "favorites"], count, min_time, max_time)


@mcp.tool(description="用真实抖音作品 ID 查询 high_quality_text 文本。ID 以字符串传递；结果已有文本时不要重复查询。", annotations=READ_ONLY)
def douyin_official_video_text(video_id: str) -> dict:
    if not isinstance(video_id, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", video_id):
        raise ValueError("请提供真实的抖音数字作品 ID。")
    return _invoke(["video", "text", "--data", "-"], {"item_id": video_id})


class BearerProtection:
    """Protect every MCP HTTP request, including discovery and tool invocation."""

    def __init__(self, app, token):
        if not token:
            raise ValueError("DOUYIN_CLI_MCP_TOKEN must be configured")
        self.app = app
        self.expected = ("Bearer " + token).encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            values = [value for key, value in scope.get("headers", []) if key.lower() == b"authorization"]
            if len(values) != 1 or not hmac.compare_digest(values[0], self.expected):
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"error":"Unauthorized"}'})
                return
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await self.app(scope, receive, send)


if __name__ == "__main__":
    app = mcp.streamable_http_app(stateless_http=True, json_response=True, host="127.0.0.1")
    uvicorn.run(
        BearerProtection(app, os.environ.get("DOUYIN_CLI_MCP_TOKEN", "")),
        host="127.0.0.1", port=int(os.environ.get("DOUYIN_CLI_MCP_PORT", "18844")),
        log_level="warning",
    )
