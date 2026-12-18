#!/usr/bin/env python3
"""打开一个长期运行的真实 Edge（CDP 9222），供内置采集复用登录态。

用法：
    .venv/Scripts/python.exe services/rpa/start_douyin_browser.py
然后在窗口里登录抖音、完成验证并保持窗口打开；采集会连接这个浏览器。
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EDGE = os.environ.get("RPA_EDGE_PATH") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PROFILE = Path(os.environ.get("RPA_DP_PROFILE") or ROOT / "var" / "dp-douyin")
PORT = int(os.environ.get("RPA_CDP_PORT") or 9222)


def main() -> int:
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            EDGE,
            f"--remote-debugging-port={PORT}",
            f"--user-data-dir={PROFILE}",
            "--no-first-run",
            "--disable-blink-features=AutomationControlled",
            "--new-window",
            "https://www.douyin.com/",
        ]
    )
    print(f"已打开 Edge（CDP {PORT}，profile {PROFILE}）。", flush=True)
    print("请登录抖音并完成可能出现的验证，然后保持窗口打开。", flush=True)
    print(f"并确保 .env 中 RPA_CDP_ADDR=127.0.0.1:{PORT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
