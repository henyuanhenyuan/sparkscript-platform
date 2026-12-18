"""Shared Douyin login state for the whole team.

The state is stored encrypted in app_meta and mirrored to a local cookie file for
the RPA/mcp processes. Any administrator can trigger a QR login on the host; the
login script posts the resulting cookies back so everyone reuses the same state.
"""

import asyncio
import base64
import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text

from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError

KEY = "douyin_login_state"
ROOT = Path(__file__).resolve().parents[4]
COOKIE_FILE = Path(
    os.environ.get("RPA_DP_COOKIES") or ROOT / "var" / "dp-douyin-cookies.json"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _fernet() -> Fernet:
    secret = (settings.session_secret or "").strip()
    if len(secret) < 32:
        raise ApiError(503, "请先配置长度不少于 32 位的 SESSION_SECRET 再保存抖音登录态。")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def _encrypt(value: str) -> str:
    return "enc:" + _fernet().encrypt(value.encode()).decode()


def _decrypt(value: str) -> str:
    value = str(value or "")
    if not value.startswith("enc:"):
        return value
    try:
        return _fernet().decrypt(value[4:].encode()).decode()
    except (InvalidToken, ValueError):
        return ""


async def _load_raw() -> dict:
    async with session_factory() as session:
        raw = (
            await session.execute(text("SELECT value FROM app_meta WHERE key = :key"), {"key": KEY})
        ).scalar_one_or_none()
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


def _cookies_of(data: dict) -> list:
    try:
        cookies = json.loads(_decrypt(str(data.get("cookies") or "")) or "[]")
    except json.JSONDecodeError:
        cookies = []
    return cookies if isinstance(cookies, list) else []


def write_cookie_file(cookies: list) -> None:
    if not cookies:
        return
    try:
        COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(cookies, ensure_ascii=False).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(dir=COOKIE_FILE.parent, prefix=".dp-cookies-", suffix=".tmp")
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            os.replace(tmp_name, COOKIE_FILE)
        except OSError:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except OSError:
        pass


async def status() -> dict:
    data = await _load_raw()
    cookies = _cookies_of(data)
    return {
        "configured": bool(cookies),
        "cookieCount": len(cookies),
        "updatedAt": data.get("updatedAt"),
        "updatedBy": data.get("updatedBy"),
        "note": data.get("note") or "",
        "cookieFile": str(COOKIE_FILE),
    }


async def save_state(cookies: list, actor: str, note: str = "") -> dict:
    data = {
        "cookies": _encrypt(json.dumps(cookies, ensure_ascii=False)),
        "updatedAt": _now(),
        "updatedBy": actor,
        "note": note[:500],
    }
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {"key": KEY, "value": json.dumps(data, ensure_ascii=False)},
        )
        await session.commit()
    await asyncio.to_thread(write_cookie_file, cookies)
    return await status()


async def clear_state() -> None:
    async with session_factory() as session:
        await session.execute(text("DELETE FROM app_meta WHERE key = :key"), {"key": KEY})
        await session.commit()
    try:
        COOKIE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


async def restore_cookie_file() -> None:
    data = await _load_raw()
    await asyncio.to_thread(write_cookie_file, _cookies_of(data))
