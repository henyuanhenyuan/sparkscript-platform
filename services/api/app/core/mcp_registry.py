"""Atomically manage legacy and encrypted MCP registrations in app_meta."""

import json
from contextlib import asynccontextmanager

from sqlalchemy import text

from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.model_settings import _decrypt_key, _encrypt_key

STORE_KEY = "mcp_servers"


def parse(raw):
    try:
        rows = json.loads(raw or "[]")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError
        return rows
    except ValueError as exc:
        raise ApiError(503, "MCP 注册表格式无效，请管理员检查已保存的配置。") from exc


def migrate(server):
    legacy = server.pop("token", "")
    if legacy and not server.get("encryptedToken"):
        value = str(legacy)
        server["encryptedToken"] = value if value.startswith("enc:gAAAA") else _encrypt_key(value)


@asynccontextmanager
async def edit_servers():
    async with session_factory.begin() as session:
        await session.execute(text("INSERT INTO app_meta(key,value) VALUES (:k,'[]') ON CONFLICT DO NOTHING"), {"k":STORE_KEY})
        raw = (await session.execute(text("SELECT value FROM app_meta WHERE key=:k FOR UPDATE"),
                                     {"k":STORE_KEY})).scalar_one()
        rows = parse(raw)
        for item in rows:
            migrate(item)
        yield rows
        encoded = json.dumps(rows, ensure_ascii=False)
        if encoded != raw:
            await session.execute(text("UPDATE app_meta SET value=:v WHERE key=:k"), {"k":STORE_KEY, "v":encoded})


async def servers():
    async with session_factory() as session:
        raw = (await session.execute(text("SELECT value FROM app_meta WHERE key=:k"), {"k":STORE_KEY})).scalar_one_or_none()
    rows = parse(raw)
    if any("token" in row for row in rows):
        async with edit_servers() as rows:
            pass
    return rows


def lookup(rows, server_id):
    server = next((row for row in rows if row.get("id") == server_id), None)
    if not server:
        raise ApiError(404, "找不到这个 MCP 服务。")
    return server


def token_for(server):
    encrypted = server.get("encryptedToken") or ""
    token = _decrypt_key(encrypted)
    if encrypted and not token:
        raise ApiError(503, "MCP 凭据无法解密，请管理员重新录入。")
    return token


def update(server, data):
    changed_url = data.get("url") is not None and data["url"] != server.get("url")
    token = data.get("token")
    if changed_url:
        server["encryptedToken"] = ""
    if changed_url or token is not None:
        server.update(status="unknown", tools=[])
        server.pop("checkedAt", None)
    if token is not None:
        server["encryptedToken"] = _encrypt_key(token)
    for key in ("url", "name", "note", "enabled", "updatedAt"):
        if key in data and data[key] is not None:
            value = data[key]
            server[key] = value.strip() if isinstance(value, str) else value
