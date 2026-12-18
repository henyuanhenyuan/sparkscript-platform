#!/usr/bin/env python3
"""扫码登录抖音并保存内置 RPA 可用的登录态。

用法：
    .venv/Scripts/python.exe services/rpa/login_douyin.py
然后按提示在打开的 Edge 窗口里扫码，登录态会保存到 var/douyin-state.json，
再把 RPA_DOUYIN_STATE 指向该文件（.env 里配置）即可。
"""

import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("RPA_DOUYIN_STATE") or ROOT / "var" / "douyin-state.json")
WAIT_SECONDS = 300


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=False)
        context = browser.new_context(locale="zh-CN", viewport={"width": 1280, "height": 860})
        page = context.new_page()
        page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60_000)
        print("请在弹出的 Edge 窗口里扫码登录抖音（最多等待 5 分钟）…", flush=True)

        deadline = time.time() + WAIT_SECONDS
        logged_in = False
        while time.time() < deadline:
            names = {cookie.get("name") for cookie in context.cookies("https://www.douyin.com")}
            if "sessionid" in names or "sid_guard" in names:
                logged_in = True
                break
            time.sleep(2)

        if not logged_in:
            print("等待超时：没有检测到抖音登录态，请重新运行本脚本。", flush=True)
            browser.close()
            return 2

        page.wait_for_timeout(1500)
        context.storage_state(path=str(OUT))
        print(f"已保存登录态：{OUT}", flush=True)
        browser.close()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
