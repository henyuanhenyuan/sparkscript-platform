"""MCP client helpers built on the official SDK."""

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

import anyio
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from app.core.config import settings
from app.core.errors import ApiError


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    unwrapped = getattr(ip, "ipv4_mapped", None) or ip
    return (
        not unwrapped.is_global
        or unwrapped.is_private
        or unwrapped.is_loopback
        or unwrapped.is_link_local
        or unwrapped.is_reserved
        or unwrapped.is_multicast
        or unwrapped.is_unspecified
    )


def safe_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "MCP 地址必须是 http(s) URL。")
    if settings.mcp_allow_private:
        return value
    try:
        infos = socket.getaddrinfo(
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise ApiError(400, "MCP 地址无法解析。") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if _is_forbidden_ip(ip):
            raise ApiError(
                400,
                "不允许访问内网 MCP 地址；如确需本机服务，请设置 MCP_ALLOW_PRIVATE=true。",
            )
    return value


async def async_safe_url(value: str) -> str:
    return await asyncio.to_thread(safe_url, value)


async def list_tools(url: str, token: str = "", timeout: float = 8.0) -> list[dict]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    client = create_mcp_http_client(headers=headers)
    async with client:
        # Match the SDK's cancellation scopes so its session cleanup shares the deadline.
        with anyio.fail_after(timeout):
            async with streamable_http_client(url, http_client=client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.list_tools()
    return [
        {
            "name": tool.name,
            "description": tool.description or "",
            "inputSchema": getattr(tool, "inputSchema", None)
            or getattr(tool, "input_schema", None)
            or {},
        }
        for tool in result.tools
    ]


async def call_tool(
    url: str,
    token: str,
    tool: str,
    arguments: dict,
    timeout: float = 120.0,
) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    client = create_mcp_http_client(headers=headers)
    async with client:
        with anyio.fail_after(timeout):
            async with streamable_http_client(url, http_client=client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(tool, arguments)
    content = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        content.append(
            {"type": getattr(item, "type", "unknown"), **({"text": text} if text is not None else {})}
        )
    return {"isError": bool(getattr(result, "isError", False)), "content": content}
