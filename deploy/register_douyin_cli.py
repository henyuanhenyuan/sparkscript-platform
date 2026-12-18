"""Register an already running official CLI adapter in the existing workbench.

Run with the API's environment and service account. The adapter token must also
be present in the environment; it is encrypted using the existing app key.
"""

import asyncio
from datetime import datetime, timezone
import json
import os
import sys
from urllib.parse import urlsplit

sys.path.insert(0, os.environ.get("DAREN_API_DIR", "/opt/daren-v2/current/services/api"))

from app.core import mcp_registry
from app.core.db import engine
from app.core.mcp_client import call_tool, list_tools, safe_url
from app.core.model_settings import _encrypt_key


SERVER_ID = "mcp_douyin_open_cli"
EXPECTED_TOOLS = {
    "douyin_official_status", "douyin_official_my_videos",
    "douyin_official_favorites", "douyin_official_video_text",
}


def tool_payload(reply):
    if reply.get("isError"):
        raise RuntimeError("Official CLI MCP tool execution failed")
    for item in reply.get("content", []):
        if item.get("type") == "text":
            value = json.loads(item["text"])
            if isinstance(value, dict):
                return value
    raise RuntimeError("Official CLI MCP response is invalid")


async def main():
    token = os.environ["DOUYIN_CLI_MCP_TOKEN"]
    port = int(os.environ.get("DOUYIN_CLI_MCP_PORT", "18844"))
    endpoint = os.environ.get("DOUYIN_CLI_MCP_URL") or f"http://127.0.0.1:{port}/mcp"
    parts = urlsplit(endpoint)
    if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "::1"} or parts.username
            or parts.query or parts.fragment or parts.path != "/mcp"):
        raise RuntimeError("Official CLI MCP adapter must be on a loopback address")
    url = safe_url(endpoint)
    tools = await list_tools(url, token, timeout=15)
    if {item["name"] for item in tools} != EXPECTED_TOOLS:
        raise RuntimeError("Unexpected tools from the official CLI adapter")
    status = tool_payload(await call_tool(url, token, "douyin_official_status", {}))
    if not status.get("ok") or status.get("data", {}).get("logged_in") is not True:
        raise RuntimeError("Complete official CLI authorization before registering")
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    async with mcp_registry.edit_servers() as servers:
        existing = next((item for item in servers if item.get("id") == SERVER_ID), None)
        if existing and existing.get("deploymentManaged") != "douyin-open-cli":
            raise RuntimeError("An unmanaged MCP entry already uses the adapter ID")
        if existing is None:
            existing = {"id": SERVER_ID, "createdAt": now}
            servers.append(existing)
        existing.update(
            name="抖音官方 CLI", url=url, enabled=True, status="online",
            note="服务器官方授权：查询自己的作品、收藏和作品文本。", tools=tools,
            encryptedToken=_encrypt_key(token), checkedAt=now, updatedAt=now,
            deploymentManaged="douyin-open-cli",
        )
    print(json.dumps({"registered": True, "tools": sorted(EXPECTED_TOOLS), "logged_in": True}, ensure_ascii=False))


async def run():
    try:
        await main()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
