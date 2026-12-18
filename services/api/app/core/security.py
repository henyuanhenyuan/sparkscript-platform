import base64
import hashlib
import hmac

from pwdlib import PasswordHash
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.errors import ApiError

COOKIE = "script_workbench_session"
SESSION_SECONDS = 7 * 24 * 60 * 60

_hasher = PasswordHash.recommended()


def hash_password(value: str) -> str:
    return _hasher.hash(value)


def verify_password(value: str, hashed: str) -> bool:
    return _hasher.verify(value, hashed)


# Argon2 spends ~50-200 ms of CPU per call; run it off the event loop.
async def hash_password_async(value: str) -> str:
    return await run_in_threadpool(hash_password, value)


async def verify_password_async(value: str, hashed: str) -> bool:
    return await run_in_threadpool(verify_password, value, hashed)


def encode64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def hmac_sha256(value: str, secret: str) -> bytes:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).digest()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def require_configured() -> None:
    if len(settings.session_secret) < 32:
        raise ApiError(503, "登录服务尚未配置完成，请联系负责人。")
