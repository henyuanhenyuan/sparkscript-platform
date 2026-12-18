#!/usr/bin/env python3
"""用 DrissionPage 打开可见 Edge，扫码登录抖音并保存到 var/dp-douyin。

用法：
    .venv/Scripts/python.exe services/rpa/login_douyin_dp.py
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import douyin_dp  # noqa: E402


def _post_state() -> None:
    """Sync the saved cookies to the API so the whole team can reuse them."""
    site = (os.environ.get("RPA_SITE") or "http://127.0.0.1:8000").rstrip("/")
    token = os.environ.get("RPA_TOKEN") or os.environ.get("REWRITE_WORKER_TOKEN") or ""
    if not token or not douyin_dp.COOKIE_FILE.exists():
        return
    try:
        cookies = json.loads(douyin_dp.COOKIE_FILE.read_text(encoding="utf-8"))
        request = urllib.request.Request(
            f"{site}/api/douyin/login-state",
            data=json.dumps({"cookies": cookies, "note": "扫码登录"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            print(f"已同步登录态到系统（{response.status}）。", flush=True)
    except Exception as error:  # noqa: BLE001 - local state still works
        print(f"同步登录态失败：{error}", flush=True)


def main() -> int:
    print("请在弹出的 Edge 窗口里扫码登录抖音（最多等待 5 分钟）…", flush=True)
    ok = douyin_dp.login(300)
    if ok:
        print(f"登录态已保存：{douyin_dp.PROFILE}，现在可以开始采集。", flush=True)
        _post_state()
        return 0
    print("等待超时：没有检测到登录态，请重新运行本脚本。", flush=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
