"""Server-owned Douyin CLI authorization with operator-private QR presentation."""

import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid

from app.core.errors import ApiError

_LOCK = threading.RLock()


def binary():
    configured = os.environ.get("DOUYIN_OPEN_CLI_BIN") or shutil.which("douyin-open-cli")
    if configured:
        return Path(configured)
    if os.name == "nt" and (local := os.environ.get("LOCALAPPDATA")):
        return Path(local) / "douyin-open-cli/bin/douyin-open-cli.exe"
    return Path.home() / ".local/bin/douyin-open-cli"


def directory():
    path = Path(os.environ.get("DOUYIN_CLI_STATE_DIR") or Path.home() / ".cache/daren-douyin-cli")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _read():
    try:
        value = json.loads((directory() / "login.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _save(value):
    folder = directory()
    path = folder / (".login-" + uuid.uuid4().hex)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(value, file)
    path.replace(folder / "login.json")


def execute(args, *, content=None):
    try:
        with _LOCK:
            result = subprocess.run([str(binary()), *args], input=content, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=90)
    except subprocess.TimeoutExpired as exc:
        raise ApiError(504, "抖音授权服务响应超时，请稍后检查登录状态。") from exc
    except OSError as exc:
        raise ApiError(503, "服务器无法运行抖音登录工具，请联系管理员。") from exc
    try:
        value = json.loads(result.stdout)
        if not isinstance(value, dict) or value.get("ok") is not True or result.returncode:
            raise ValueError
        if not isinstance(value.get("data"), dict):
            raise ValueError
    except ValueError as exc:
        # CLI output and stderr can contain private authorization material.
        raise ApiError(502, "抖音授权暂未完成，请稍后检查；二维码过期后可重新生成。") from exc
    return value


def _expiry(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return 0


def _qr(path):
    path = Path(path)
    if not re.fullmatch(r"douyin-login-[0-9]+\.png", path.name) or path.is_symlink() or path.resolve().parent != Path(tempfile.gettempdir()).resolve():
        raise ApiError(502, "抖音返回的二维码文件无效，请重新生成。")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 256_000:
                raise ValueError
            data = file.read(256_001)
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 256_000:
            raise ValueError
    except (OSError, ValueError) as exc:
        raise ApiError(502, "二维码暂时无法读取，请重新生成。") from exc
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def _credentials():
    if not binary().is_file():
        return {"installed": False, "loggedIn": False, "loginStatus": "idle"}
    data = execute(["auth", "status"])["data"]
    account = str(data.get("open_id") or "")
    return {
        "installed": True, "loggedIn": data.get("logged_in") is True,
        "accountLabel": account[:4] + "…" + account[-4:] if len(account) > 8 else "",
        "credentialExpiresAt": data.get("expires_at"),
        "reauthorizationRequired": data.get("reauthorization_required") is True,
        "loginStatus": "idle",
    }


def _view(actor, credentials=None):
    result = credentials if credentials is not None else _credentials()
    pending = _read()
    if not pending:
        return result
    expired = _expiry(pending.get("expiresAt")) <= time.time()
    if pending.get("actor") != actor:
        return {**result, "loginBusy": not expired}
    result.update(flowId=pending["id"], loginStatus="expired" if expired else "pending", expiresAt=pending["expiresAt"], retryAfterSeconds=pending.get("retryAfterSeconds", 2))
    if not expired:
        result["qrDataUrl"] = _qr(pending["qrImagePath"])
    return result


def status(actor):
    with _LOCK:
        return _view(actor)


def begin(actor, force=False):
    with _LOCK:
        if not binary().is_file():
            raise ApiError(503, "服务器尚未安装抖音登录工具，请联系管理员。")
        pending = _read()
        active = pending and _expiry(pending.get("expiresAt")) > time.time()
        if active and pending.get("actor") != actor:
            raise ApiError(409, "另一位管理员正在扫码登录，请等待本次授权结束。")
        if active and not force:
            return _view(actor)
        args = ["auth", "login", "--begin"] + (["--force"] if force else [])
        data = execute(args)["data"]
        if data.get("status") == "success":
            result = _credentials()
            if result["loggedIn"] is not True:
                raise ApiError(502, "尚未确认抖音账号授权，请稍后检查登录状态。")
            (directory() / "login.json").unlink(missing_ok=True)
            return {**result, "loginStatus": "success"}
        if data.get("status") != "pending" or not _expiry(data.get("expires_at")) or not isinstance(data.get("qr_image_path"), str):
            raise ApiError(502, "暂未取得有效的登录二维码，请稍后重试。")
        _qr(data["qr_image_path"])
        _save({"actor": actor, "id": uuid.uuid4().hex, "qrImagePath": data["qr_image_path"], "expiresAt": data["expires_at"], "retryAfterSeconds": max(1, min(30, int(data.get("retry_after_seconds") or 2))), "nextPollAt": 0})
        return _view(actor)


def complete(actor, flow_id):
    with _LOCK:
        pending = _read()
        if pending.get("actor") != actor or pending.get("id") != flow_id:
            raise ApiError(404, "本次登录已更新，请刷新页面查看当前状态。")
        if _expiry(pending.get("expiresAt")) <= time.time():
            raise ApiError(410, "二维码已过期，请重新生成。")
        if time.time() < pending.get("nextPollAt", 0):
            return _view(actor)
        data = execute(["auth", "login", "--complete"])["data"]
        if data.get("status") == "success":
            result = _credentials()
            if result["loggedIn"] is not True:
                raise ApiError(502, "尚未确认抖音账号授权，请稍后检查登录状态。")
            (directory() / "login.json").unlink(missing_ok=True)
            return {**result, "loginStatus": "success"}
        if data.get("status") != "pending":
            raise ApiError(502, "抖音尚未确认本次登录，请稍后检查。")
        pending["retryAfterSeconds"] = max(1, min(30, int(data.get("retry_after_seconds") or 2)))
        pending["nextPollAt"] = time.time() + pending["retryAfterSeconds"]
        _save(pending)
        return _view(actor)
