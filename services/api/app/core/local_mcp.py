"""Register and start the bundled local DrissionPage MCP server."""

import asyncio
import os
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.core.mcp_registry import edit_servers

ROOT = Path(__file__).resolve().parents[4]
MCP_ID = "mcp_douyin_dp"
MCP_PORT = int(os.environ.get("DOUYIN_MCP_PORT") or 8765)
MCP_URL = f"http://127.0.0.1:{MCP_PORT}/mcp"
_CHILD: subprocess.Popen | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _port_open() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", MCP_PORT)) == 0


def start_local_mcp() -> None:
    global _CHILD
    if _CHILD is not None and _CHILD.poll() is None:
        return
    if _port_open():
        return
    script = ROOT / "services" / "mcp" / "douyin_mcp.py"
    if not script.exists():
        return
    try:
        _CHILD = subprocess.Popen(
            [sys.executable, str(script)],
            cwd=str(ROOT),
            env=os.environ.copy(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001 - local MCP is optional
        pass


def shutdown_local_mcp() -> None:
    global _CHILD
    child = _CHILD
    _CHILD = None
    if child is None or child.poll() is not None:
        return
    try:
        child.terminate()
        child.wait(timeout=3)
    except Exception:  # noqa: BLE001
        try:
            child.kill()
        except Exception:  # noqa: BLE001
            pass


async def ensure_local_mcp() -> None:
    """Start the local server and make sure it is listed in the MCP settings."""
    script_exists = (ROOT / "services" / "mcp" / "douyin_mcp.py").is_file()
    if not script_exists and not await asyncio.to_thread(_port_open):
        return
    await asyncio.to_thread(start_local_mcp)
    async with edit_servers() as servers:
        if any(item.get("id") == MCP_ID for item in servers):
            return
        now = _now()
        servers.append({
            "id": MCP_ID,
            "name": "抖音采集（DrissionPage）",
            "url": MCP_URL,
            "note": "本机 DrissionPage 采集：先扫码登录一次，再搜索候选。",
            "enabled": True,
            "builtin": True,
            "status": "unknown",
            "createdAt": now,
            "updatedAt": now,
        })
