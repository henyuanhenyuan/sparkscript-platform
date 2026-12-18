"""Open a fresh, unsigned-in local browser, exercise the official role selector, then close it."""
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/sources"))
from buyin_browser import launch_options
from buyin_setup_browser import HOME, permitted, restrict


def main():
    with sync_playwright() as pw:
        options=launch_options(pw.chromium)
        if options is None:
            raise RuntimeError("请安装 Edge、Chrome 或 Playwright Chromium。")
        with pw.chromium.launch(headless=False,**options) as browser:
            context=browser.new_context(accept_downloads=False,locale="zh-CN",no_viewport=True)
            restrict(context)
            page=context.new_page()
            page.goto(HOME,wait_until="domcontentloaded",timeout=45000)
            role=page.get_by_text("登录达人工作台",exact=True)
            role.wait_for(state="visible",timeout=30000)
            print("官方入口可点击",flush=True)
            role.click(timeout=10000)
            stop=time.monotonic()+40
            while time.monotonic()<stop:
                for tab in context.pages:
                    if not permitted(tab.url):
                        raise AssertionError("未识别的顶层登录域")
                    for frame in tab.frames:
                        loc=urlsplit(frame.url)
                        if loc.hostname=="open.douyin.com" and loc.path.startswith("/qrconnect"):
                            if frame.locator("body").inner_text(timeout=5000).strip() or frame.locator("canvas,img").count():
                                print("官方登录框已载入",tab.title(),"open.douyin.com/qrconnect",flush=True)
                                return
                if context.pages:
                    context.pages[-1].wait_for_timeout(300)
            raise AssertionError("未观察到加载完成的官方扫码框")


if __name__=="__main__":
    main()
