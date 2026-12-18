"""Admin-managed HTTP connections. Only the server resolves their credentials."""

import ipaddress
import json
import os
import re
import socket
from urllib.parse import urlsplit

import httpx
from pydantic import HttpUrl, TypeAdapter, ValidationError
from sqlalchemy import text

from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.model_settings import _decrypt_key, _encrypt_key, _openai_root

PREFIX = "integration:"
API_CHAT = "api-chat"
RETIRED_CHAT = "production-chat"
BUILTINS = {
    API_CHAT: ("API 模型（OpenAI 兼容）", "llm"),
    "tikhub": ("TikHub 抖音数据", "source"),
    "searxng": ("SearXNG 跨平台搜索", "source"), "discovery": ("商品视频采样", "http"),
    "buyin": ("巨量百应 GMV", "http"), "benchmarks": ("全网相似内容对标检索", "http"),
}


def identifier(value):
    if value == RETIRED_CHAT:
        raise ApiError(404, "该模型接口已移除，请使用 API 模型接口。")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
        raise ApiError(400, "接口标识须为小写字母开头的英文、数字或短横线，最多 64 个字符。")
    return PREFIX + value


def _check_metadata_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip in {ipaddress.ip_address("100.100.100.200")}:
        raise ApiError(400, "接口地址不能指向元数据、组播或未指定地址。")


def validate_url(value):
    try:
        url = str(TypeAdapter(HttpUrl).validate_python(value.strip()))
    except (ValidationError, AttributeError) as exc:
        raise ApiError(400, "请输入完整的 HTTP(S) 接口地址。") from exc
    uri = urlsplit(url)
    if uri.username is not None or uri.password is not None or uri.query or uri.fragment:
        raise ApiError(400, "接口地址不能含账号、密码、查询串或片段，凭据请填写到密钥栏。")
    host = (uri.hostname or "").rstrip(".").lower()
    if host in {"metadata.google.internal", "metadata.google", "instance-data", "instance-data.ec2.internal"}:
        raise ApiError(400, "接口地址不能指向主机元数据服务。")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(
                host,
                uri.port or (443 if uri.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except OSError:
            return url
        for info in infos:
            try:
                _check_metadata_ip(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
        return url
    _check_metadata_ip(ip)
    return url


def public(record):
    return {**{key: record[key] for key in ("id", "name", "kind", "baseUrl", "model", "enabled")},
            "hasKey": bool(record.get("encryptedKey")), "configured": True}


def default_record(connection_id):
    name, kind = BUILTINS[connection_id]
    bases = {API_CHAT: settings.studio_api_base_url, "tikhub": os.environ.get("TIKHUB_BASE_URL", "https://api.tikhub.io"),
             "searxng": os.environ.get("SEARXNG_URL", "http://searxng:8080")}
    try:
        base = validate_url(bases[connection_id]) if bases.get(connection_id) else ""
    except ApiError:
        base = ""  # Never expose an operator's environment credentials embedded in a URL.
    return {"id": connection_id, "name": name, "kind": kind, "baseUrl": base, "model": "",
            "hasKey": False, "enabled": True, "configured": False}


async def listing():
    async with session_factory() as session:
        saved = (await session.execute(
            text("SELECT value FROM app_meta WHERE key LIKE 'integration:%' AND key <> :retired ORDER BY key"),
            {"retired": PREFIX + RETIRED_CHAT},
        )).scalars()
        records = {k: default_record(k) for k in BUILTINS}
        for raw in saved:
            row = json.loads(raw)
            records[row["id"]] = public(row)
    return list(records.values())


async def get_connection(connection_id):
    """None uses deployment defaults. A disabled saved record overrides those defaults."""
    key = identifier(connection_id)
    async with session_factory() as session:
        record = await read_record(session, key)
    if record is None:
        return None
    encrypted = record.pop("encryptedKey", "")
    secret = _decrypt_key(encrypted) if record["enabled"] and encrypted else ""
    if encrypted and record["enabled"] and not secret:
        raise ApiError(503, "接口凭据无法解密，请管理员重新录入。")
    return {**record, "apiKey": secret}


async def audit(session, uid, ip, action):
    await session.execute(text("INSERT INTO auth_events(user_id,action,ip) VALUES (:uid,:action,:ip)"),
                          {"uid": uid, "action": action, "ip": ip})


def encrypt_credential(supplied: str) -> str:
    if supplied and (len(settings.session_secret.strip()) < 32 or settings.session_secret.startswith("change-me")
                     or any(ord(c) < 32 or ord(c) > 126 for c in supplied)):
        raise ApiError(400, "请配置有效的 SESSION_SECRET（至少 32 个字符），并填写有效的单行接口密钥。")
    return _encrypt_key(supplied)


async def lock_record(session, key: str) -> dict:
    # The initial insert also serializes concurrent first writes for this key.
    await session.execute(text("INSERT INTO app_meta(key,value) VALUES (:key,'{}') ON CONFLICT DO NOTHING"), {"key": key})
    row = await session.execute(text("SELECT value FROM app_meta WHERE key=:key FOR UPDATE"), {"key": key})
    return json.loads(row.scalar_one())


async def read_record(session, key: str) -> dict | None:
    raw = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key"), {"key": key})).scalar_one_or_none()
    return json.loads(raw) if raw is not None else None


async def write_record(session, key: str, record: dict) -> None:
    await session.execute(text("UPDATE app_meta SET value=:value WHERE key=:key"),
                          {"key": key, "value": json.dumps(record, ensure_ascii=False)})


async def _api_selected(session) -> bool:
    from app.core.research.model_selection import KEY

    selected = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key"),
                                      {"key": KEY})).scalar_one_or_none()
    return (settings.studio_model_mode if selected is None else selected) == "api"


async def save(connection_id, args, uid, ip):
    key = identifier(connection_id)
    if connection_id in BUILTINS and args["kind"] != BUILTINS[connection_id][1]:
        raise ApiError(400, "内置业务接口的类型不能变更。")
    base = validate_url(args["baseUrl"]) if args["baseUrl"] else ""
    if args["enabled"] and not base:
        raise ApiError(400, "启用接口前需要填写地址。")
    model = args.get("model", "").strip()
    supplied = encrypt_credential(args["apiKey"].strip()) if "apiKey" in args else None

    def retained_key(old):
        if supplied is not None:
            return supplied
        if old.get("baseUrl") == base and old.get("kind") == args["kind"]:
            return old.get("encryptedKey", "")
        return ""

    expected = None
    validated = False
    if connection_id == API_CHAT and args["enabled"]:
        from app.core.research.model_selection import check_model

        async with session_factory() as session:
            expected = await read_record(session, key) or {}
            needs_validation = await _api_selected(session)
        if needs_validation:
            encrypted = retained_key(expected)
            credential = _decrypt_key(encrypted)
            if encrypted and not credential:
                raise ApiError(503, "接口凭据无法解密，请重新录入密钥。")
            await check_model("api", model, config={"provider": "openai-compatible", "baseUrl": base,
                "chatModel": model, "apiKey": credential})
            validated = True

    async with session_factory.begin() as session:
        old = await lock_record(session, key)
        if expected is not None and (old != expected or (not validated and await _api_selected(session))):
            raise ApiError(409, "接口配置或当前模型已变更，请刷新后再保存。")
        record = {"id": connection_id, "name": args["name"], "kind": args["kind"], "baseUrl": base,
                  "model": model, "enabled": args["enabled"], "encryptedKey": retained_key(old)}
        await write_record(session, key, record)
        await audit(session, uid, ip, "integration_save:" + connection_id)
    return public(record)


async def remove(connection_id, uid, ip):
    key = identifier(connection_id)
    async with session_factory.begin() as session:
        await session.execute(text("DELETE FROM app_meta WHERE key=:key"), {"key": key})
        await audit(session, uid, ip, "integration_delete:" + connection_id)


async def test_saved(connection_id):
    record = await get_connection(connection_id)
    if record is None or not record["enabled"]:
        raise ApiError(409, "请先保存并启用该接口。")
    url = record["baseUrl"]
    method = "HEAD"
    verify_tikhub = connection_id == "tikhub" and url.rstrip("/") == "https://api.tikhub.io"
    credential_ok = False
    if verify_tikhub:
        if not record["apiKey"]:
            raise ApiError(409, "请先填写 TikHub 密钥。")
        method, url = "GET", url.rstrip("/") + "/api/v1/tikhub/user/get_user_info"
    if record["kind"] == "llm":
        method, url = "GET", _openai_root(url.rstrip("/")) + "/models"
    headers = {"Authorization": "Bearer " + record["apiKey"]} if record["apiKey"] else {}
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            async with client.stream(method, url, headers=headers) as response:
                status = response.status_code
                if verify_tikhub and response.is_success:
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 32_768:
                            raise ApiError(502, "TikHub 返回的账号验证响应过大。")
                    try:
                        data = json.loads(body)
                        user = data.get("user_data") if isinstance(data, dict) else None
                        credential_ok = (isinstance(user, dict) and data.get("code") == 200
                                         and not user.get("account_disabled") and user.get("is_active") is not False)
                    except (UnicodeError, ValueError):
                        credential_ok = False
    except httpx.RequestError as exc:
        raise ApiError(503, "接口连接失败，请检查地址和本地服务。") from exc
    reachable = 200 <= status < 300
    if verify_tikhub:
        message = ("TikHub 密钥已通过官方账号验证。" if credential_ok else
                   f"TikHub 返回 HTTP {status}，账号验证未通过。")
        return {"ok": credential_ok, "reachable": True, "statusCode": status, "message": message}
    probe_unsupported = status == 405 and method == "HEAD"
    message = "接口已响应。" if reachable else f"服务返回 HTTP {status}。"
    if probe_unsupported:
        message = "服务已响应，未提供 HEAD 探测方法。"
    return {"ok": reachable, "reachable": True, "statusCode": status,
            "probeUnsupported": probe_unsupported, "message": message}