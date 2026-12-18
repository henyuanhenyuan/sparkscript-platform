"""启动本机内置 RPA 进程（可选）。

网页「开始采集」默认只登记请求；影刀先领。影刀不在线且内置 RPA 也没跑时，
用户可以在面板点「启动内置 RPA」，由 API 在宿主机拉起 services/rpa/agent.py。
"""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from app.core import rpa_jobs
from app.core.config import settings
from app.core.errors import ApiError

_START_LOCK = asyncio.Lock()
_CHILD: subprocess.Popen | None = None
_LAST_START_AT = 0.0
_START_COOLDOWN_SECONDS = 5.0


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def agent_path() -> Path:
    return _repo_root() / "services" / "rpa" / "agent.py"


def _in_container() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("RUNNING_IN_DOCKER") == "1"


async def start_agent() -> dict:
    global _CHILD, _LAST_START_AT
    async with _START_LOCK:
        if await rpa_jobs.agent_online():
            return {"started": False, "agentOnline": True, "message": "内置 RPA 已在运行。"}
        if _CHILD is not None and _CHILD.poll() is None:
            return {"started": False, "agentOnline": False, "message": "内置 RPA 正在启动，请稍候。"}
        if time.monotonic() - _LAST_START_AT < _START_COOLDOWN_SECONDS:
            return {"started": False, "agentOnline": False, "message": "内置 RPA 刚启动，请稍候几秒后再试。"}
        if _in_container():
            raise ApiError(
                409,
                "API 运行在容器里，无法拉起宿主机的浏览器 RPA；请手动运行 services/rpa/agent.py。",
            )
        script = agent_path()
        if not script.exists():
            raise ApiError(503, "找不到 services/rpa/agent.py，无法启动内置 RPA。")
        root = _repo_root()
        log_dir = root / "var"
        log_dir.mkdir(exist_ok=True)
        env = dict(os.environ)
        env.setdefault("RPA_SITE", settings.rpa_agent_site or "http://127.0.0.1:8000")
        token = settings.rpa_token or settings.rewrite_worker_token
        if token:
            env["RPA_TOKEN"] = token
        env.setdefault("RPA_HEADLESS", "1" if settings.rpa_headless else "0")
        for key, value in {
            "RPA_DOUYIN_STATE": settings.rpa_douyin_state,
            "RPA_BUYIN_STATE": settings.rpa_buyin_state,
            "RPA_BUYIN_URL": settings.rpa_buyin_url,
            "RPA_OLLAMA_URL": settings.rpa_ollama_url or settings.ollama_base_url,
        }.items():
            if value:
                env.setdefault(key, str(value))
        kwargs: dict = {"cwd": str(root), "env": env, "stderr": subprocess.STDOUT}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        with open(log_dir / "rpa-agent.log", "a", encoding="utf-8") as log_file:
            _CHILD = subprocess.Popen([sys.executable, str(script), "--poll"], stdout=log_file, **kwargs)
        _LAST_START_AT = time.monotonic()
    return {
        "started": True,
        "agentOnline": False,
        "message": "已启动内置 RPA，日志见 var/rpa-agent.log；若未安装 Playwright 会写阻断原因。",
    }
