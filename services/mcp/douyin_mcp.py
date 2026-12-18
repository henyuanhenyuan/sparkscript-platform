#!/usr/bin/env python3
"""本地 DrissionPage MCP：抖音登录状态与搜索采集工具。

以 streamable HTTP 暴露在 http://127.0.0.1:8765/mcp，由 API 启动并自动注册到
「设置 · MCP」。使用本机 Edge 的独立 profile（var/dp-douyin），扫码登录一次即可复用。
"""

import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "rpa"))

import douyin_dp  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402

PORT = int(os.environ.get("DOUYIN_MCP_PORT") or 8765)
_LOGIN_LOCK = threading.Lock()
_LOGIN_PROC: subprocess.Popen | None = None

mcp = MCPServer(
    "drissionpage-douyin",
    instructions=(
        "抖音采集工具。首次使用先调用 douyin_start_login 打开扫码窗口，用户扫码后"
        "调用 douyin_login_status 确认；之后用 douyin_search 搜索候选。"
    ),
)


@mcp.tool(description="检查抖音是否已登录，并返回浏览器 profile 路径。")
def douyin_login_status() -> dict:
    with douyin_dp._SEARCH_LOCK:
        page, owned = douyin_dp.connect_or_launch(headless=True)
        try:
            page.get("https://www.douyin.com/")
            page.wait.doc_loaded()
            page.wait(2)
            return {"loggedIn": douyin_dp.logged_in(page), "profile": str(douyin_dp.PROFILE)}
        finally:
            if owned:
                page.quit()


@mcp.tool(description="在后台打开可见 Edge 窗口，让用户扫码登录抖音（不阻塞调用）。")
def douyin_start_login() -> dict:
    global _LOGIN_PROC
    script = ROOT / "services" / "rpa" / "login_douyin_dp.py"
    if not script.exists():
        return {"started": False, "message": "找不到登录脚本。"}
    with _LOGIN_LOCK:
        if _LOGIN_PROC is not None and _LOGIN_PROC.poll() is None:
            return {"started": False, "message": "扫码登录窗口已在运行中，请在已打开的窗口完成登录。"}
        _LOGIN_PROC = subprocess.Popen([sys.executable, str(script)], cwd=str(ROOT))
    return {"started": True, "message": "已打开扫码窗口，登录成功后即可使用 douyin_search。"}


@mcp.tool(description="搜索抖音视频，返回按点赞排序的合格候选（近1个月、粉丝≤10万、挂小黄车，含小黄车链接）。")
def douyin_search(query: str, limit: int = 10) -> dict:
    try:
        data = douyin_dp.search(query, max(1, min(int(limit), 10)))
    except douyin_dp.Blocked as error:
        return {"ok": False, "error": str(error)}
    except Exception as error:  # noqa: BLE001 - surface failures to the caller
        return {"ok": False, "error": f"采集失败：{error}"}
    return {"ok": True, **data}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=PORT,
        streamable_http_path="/mcp",
    )
