"""Use the same installed Chromium browser for interactive authorization and GMV collection."""

import os
import sys
from importlib.util import find_spec
from pathlib import Path


def installed_windows_browser():
    if sys.platform=="win32":
        installations=[("msedge",Path("Microsoft/Edge/Application/msedge.exe")),
                       ("chrome",Path("Google/Chrome/Application/chrome.exe"))]
        for channel,relative in installations:
            for name in ("ProgramFiles(x86)","PROGRAMFILES","LOCALAPPDATA"):
                location=os.environ.get(name)
                if location and (path:=Path(location)/relative).is_file():
                    return {"channel":channel,"executable_path":str(path)}


def launch_options(chromium):
    installed=installed_windows_browser()
    if installed:
        return installed
    bundled=Path(chromium.executable_path)
    if bundled.is_file():
        # Use the exact full browser executable in both headed and headless modes.
        return {"executable_path":str(bundled)}
    return None


def browser_available():
    try:
        if installed_windows_browser():
            return find_spec("playwright.sync_api") is not None
        from playwright.sync_api import sync_playwright
        with sync_playwright() as browser_api:
            return launch_options(browser_api.chromium) is not None
    except (OSError,RuntimeError,ImportError):
        return False
