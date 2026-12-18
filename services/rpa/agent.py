#!/usr/bin/env python3
"""内置 RPA 采集进程。

网页「开始采集」只登记请求；影刀先领。超过宽限期仍没人领时，这个进程领取并
用本机浏览器尽力采集，结果通过 POST /api/rpa 写回。缺条件时记录阻断原因，不伪造。

用法：
    python services/rpa/agent.py --poll          # 常驻，被 API 拉起时用
    python services/rpa/agent.py --once          # 处理一轮后退出
    python services/rpa/agent.py --task task_xxx # 直接领取并处理指定任务
"""

import argparse
import asyncio
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collector  # noqa: E402

SITE = (os.environ.get("RPA_SITE") or "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("RPA_TOKEN") or os.environ.get("REWRITE_WORKER_TOKEN") or ""
POLL_SECONDS = float(os.environ.get("RPA_POLL_SECONDS") or "5")
CONCURRENCY = max(1, int(os.environ.get("RPA_CONCURRENCY") or "2"))
JOB_TIMEOUT = float(os.environ.get("RPA_JOB_TIMEOUT_SECONDS") or "600")
_PROGRESS_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="rpa-progress")


class RpaError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _headers() -> dict:
    headers = {"Content-Type": "application/json", "X-RPA-Client": "builtin"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return headers


def call(payload: dict, timeout: int = 60) -> dict:
    request = urllib.request.Request(
        f"{SITE}/api/rpa",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {}
        message = data.get("error") or data.get("detail") or raw or f"HTTP {error.code}"
        raise RpaError(error.code, str(message)) from error


def log(message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def process(task_id: str, known_stage: str | None = None) -> bool:
    try:
        claimed = call({"action": "claim", "taskId": task_id})
    except RpaError as error:
        log(f"claim {task_id} 失败：{error.message}")
        return False
    token = claimed.get("token")
    task = claimed.get("task") or {}
    stage = known_stage or _stage_for(task)
    if not token or not stage:
        log(f"{task_id} 没有可执行的采集阶段")
        return False
    log(f"领取 {task_id} · {stage}")
    revision = int(task.get("revision") or 0)
    try:
        progressed = call(
            {
                "action": "save",
                "taskId": task_id,
                "token": token,
                "update": {
                    "action": "research_progress",
                    "expectedRevision": revision,
                    "payload": {
                        "step": stage,
                        "state": "running",
                        "message": "内置 RPA 已开始采集，正在打开浏览器。",
                    },
                },
            }
        )
        revision = int(((progressed.get("task") or {}).get("revision")) or revision)
    except RpaError as error:
        log(f"{task_id} 写进度失败：{error.message}")

    progress_lock = threading.Lock()
    progress_state = {"revision": revision, "last": time.monotonic(), "busy": False}

    def send_progress(payload: dict) -> None:
        with progress_lock:
            expected_rev = progress_state["revision"]
        try:
            progressed = call(
                {
                    "action": "save",
                    "taskId": task_id,
                    "token": token,
                    "update": {
                        "action": "research_progress",
                        "expectedRevision": expected_rev,
                        "payload": payload,
                    },
                },
                timeout=10,
            )
            with progress_lock:
                progress_state["revision"] = int(
                    ((progressed.get("task") or {}).get("revision")) or progress_state["revision"]
                )
        except RpaError as error:
            log(f"{task_id} 写进度失败：{error.message}")
        except Exception as error:  # noqa: BLE001 - never drop busy flag or crash worker thread
            log(f"{task_id} 写进度异常：{error}")
        finally:
            with progress_lock:
                progress_state["busy"] = False

    def progress(message: str, data: dict | None = None) -> None:
        # 进度上报走独立线程，避免网络慢时阻塞采集事件循环；上一笔未完成则跳过本轮。
        now = time.monotonic()
        with progress_lock:
            if now - progress_state["last"] < 5 or progress_state["busy"]:
                return
            progress_state["last"] = now
            progress_state["busy"] = True
        payload = {"step": stage, "state": "running", "message": message[:500]}
        if data:
            payload.update(
                {key: value for key, value in data.items() if isinstance(value, (int, float, str))}
            )
        _PROGRESS_EXECUTOR.submit(send_progress, payload)

    config = collector.Config.from_env()
    stop_heartbeat = threading.Event()

    def heartbeat() -> None:
        while not stop_heartbeat.wait(20):
            progress("采集中，请稍候…")

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        action, payload, summary = asyncio.run(
            asyncio.wait_for(collector.collect(task, stage, config, progress), timeout=JOB_TIMEOUT)
        )
    except asyncio.TimeoutError:
        log(f"{task_id} 超时：超过 {int(JOB_TIMEOUT)} 秒")
        _release(
            task_id,
            token,
            f"采集超过 {int(JOB_TIMEOUT)} 秒未完成，已释放任务；请检查网络、登录态，或调小候选目标。",
        )
        return False
    except collector.Blocked as error:
        log(f"{task_id} 阻断：{error}")
        _release(task_id, token, str(error))
        return False
    except Exception as error:  # noqa: BLE001 - always report instead of dying silently
        log(f"{task_id} 异常：{error}")
        _release(task_id, token, f"内置 RPA 采集异常：{error}")
        return False
    finally:
        stop_heartbeat.set()

    deadline_wait = time.monotonic() + 15
    while progress_state["busy"] and time.monotonic() < deadline_wait:
        time.sleep(0.1)
    revision = int(progress_state["revision"])
    try:
        call(
            {
                "action": "save",
                "taskId": task_id,
                "token": token,
                "update": {"action": action, "expectedRevision": revision, "payload": payload},
            },
            timeout=120,
        )
    except RpaError as error:
        log(f"{task_id} 写入失败：{error.message}")
        _release(task_id, token, f"采集材料校验未通过：{error.message}")
        return False
    log(f"{task_id} 完成：{summary}")
    return True


def _stage_for(task: dict) -> str:
    pipeline = task.get("pipeline") or {}
    if pipeline.get("buyin") or pipeline.get("searchBasis"):
        return "douyin_search"
    return "selling_points"


def _release(task_id: str, token: str, message: str) -> None:
    try:
        call(
            {
                "action": "release",
                "taskId": task_id,
                "token": token,
                "blocked": True,
                "message": message[:4000],
            }
        )
    except RpaError as error:
        log(f"{task_id} 记录阻断失败：{error.message}")


def main() -> int:
    parser = argparse.ArgumentParser(description="daren-v2 内置 RPA 采集进程")
    parser.add_argument("--poll", action="store_true", help="常驻轮询（默认）")
    parser.add_argument("--once", action="store_true", help="处理一轮后退出")
    parser.add_argument("--task", help="直接处理指定产品任务")
    parser.add_argument("--stage", choices=["selling_points", "douyin_search"])
    args = parser.parse_args()

    if not TOKEN:
        print("缺少 RPA_TOKEN / REWRITE_WORKER_TOKEN，无法连接 API。", file=sys.stderr)
        return 2
    if args.task:
        return 0 if process(args.task, args.stage) else 1

    executor = ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix="rpa-job")
    running: dict[str, Future] = {}
    while True:
        try:
            result = call({"action": "jobs"}, timeout=30)
            jobs = result.get("jobs") or []
            for job in jobs:
                task_id = job.get("taskId")
                if not task_id:
                    continue
                current = running.get(task_id)
                if current and not current.done():
                    continue
                running[task_id] = executor.submit(process, task_id, job.get("stage"))
            running = {task_id: future for task_id, future in running.items() if not future.done()}
            if jobs:
                log(f"分派 {len(jobs)} 个采集任务，当前并发 {len(running)}/{CONCURRENCY}。")
            elif not running:
                log("没有待领取的内置 RPA 任务；等待影刀或下一轮。")
        except RpaError as error:
            log(f"读取任务失败：{error.message}")
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            log(f"连接 API 失败：{error}")
        if args.once:
            executor.shutdown(wait=True)
            return 0
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
