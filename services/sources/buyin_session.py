"""Retain official Buyin browser profiles and scoped authentication storage."""
import json
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Error
from buyin_scope import BUYIN, LOGIN_PATH, host

ORIGIN = "https://" + BUYIN
SSO_HOST = "buyin-daren-sso.jinritemai.com"
SSO_ORIGIN = "https://" + SSO_HOST


def profile_path(folder, actor, workbench_session=None):
    from app.core import buyin_setup_store as store

    folder = Path(folder)
    return folder / "browsers" / store._actor_index(folder, actor, workbench_session).stem


def needs_temporary_import(saved, profile):
    return (bool(saved) and not (profile / "Default" / "Preferences").is_file()
            and not callable(getattr(BrowserContext, "set_storage_state", None)))


def reusable_cookie(cookie, now):
    domain = str(cookie.get("domain", "")).lstrip(".").lower()
    expires = cookie.get("expires", -1)
    return (domain in {BUYIN, SSO_HOST, "jinritemai.com"} or domain.endswith("." + BUYIN)) and (
        cookie.get("value") and (expires == -1 or expires > now)
    )


def clear_expired_login(context):
    context.clear_cookies()
    fresh = context.new_page()
    for page in context.pages:
        if page is not fresh:
            page.close()
    session = context.new_cdp_session(fresh)
    try:
        for origin in (ORIGIN, SSO_ORIGIN):
            session.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
    finally:
        session.detach()


def open_profile(chromium, folder, actor, *, saved=None, headless=False, workbench_session=None):
    from app.core import buyin_setup_store as store
    from buyin_browser import launch_options
    from buyin_scope import NeedsPage
    options = launch_options(chromium)
    if options is None:
        raise NeedsPage("未找到可用的百应核对浏览器。")
    profile = profile_path(folder, actor, workbench_session)
    store.private_dir(profile.parent)
    store.private_dir(profile)
    initialized = (profile / "Default" / "Preferences").is_file()
    expired = store.get(store._actor_index(Path(folder), actor, workbench_session)).get("expired") is True
    viewport = {"no_viewport": True}
    if headless:
        from app.core import buyin_remote
        viewport = {"viewport": {"width": buyin_remote.WIDTH, "height": buyin_remote.HEIGHT}}
    if not expired and needs_temporary_import(saved, profile):
        # Older Playwright can only import the complete saved state when creating a context.
        browser = chromium.launch(headless=headless, **options)
        try:
            context = browser.new_context(storage_state=str(saved), accept_downloads=False, locale="zh-CN", **viewport)
            restore(context, state_path=saved)
            return context
        except Exception:
            browser.close()
            raise
    context = chromium.launch_persistent_context(str(profile), headless=headless, accept_downloads=False,
                                                locale="zh-CN", **viewport, **options)
    try:
        if expired:
            clear_expired_login(context)
        elif saved and not initialized:
            context.set_storage_state(str(saved))
        elif saved and workbench_session is not None:
            restore_missing_cookies(context, saved)
        if saved and not expired:
            restore(context, state_path=saved)
        return context
    except Exception:
        context.close()
        raise


def restore_missing_cookies(context, saved):
    """The browser may discard session cookies when its scoped profile closes."""
    try:
        storage = json.loads(Path(saved).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    def identity(cookie):
        return cookie["name"], cookie["domain"], cookie["path"], cookie.get("partitionKey")

    existing = {identity(cookie) for cookie in context.cookies()}
    now = time.time()
    missing = [cookie for cookie in storage.get("cookies", [])
               if reusable_cookie(cookie, now) and identity(cookie) not in existing]
    if missing:
        context.add_cookies(missing)


def capture(context, *, page=None):
    storage = context.storage_state(indexed_db=True)
    sessions = {}
    pages = [(False, page)] if page is not None else []
    for candidate in reversed(context.pages):
        if candidate is page:
            continue
        try:
            pages.append((not candidate.evaluate("document.visibilityState === 'visible'"), candidate))
        except Error:
            pass
    for _, candidate in sorted(pages, key=lambda entry: entry[0]):
        for frame in candidate.frames:
            if host(frame.url) != BUYIN or LOGIN_PATH.search(urlsplit(frame.url).path) or ORIGIN in sessions:
                continue
            try:
                values = frame.evaluate("Object.fromEntries(Object.entries(sessionStorage))")
                if isinstance(values, dict) and values and len(json.dumps(values)) <= 1_000_000:
                    sessions[ORIGIN] = values
            except Error:
                pass
    return storage, sessions


def restore(context, sessions=None, *, state_path=None):
    if sessions is None and state_path:
        file = Path(state_path).with_name("session-storage.json")
        try:
            if file.stat().st_size <= 1_000_000:
                sessions = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    entries = sessions.get(ORIGIN) if isinstance(sessions, dict) else None
    if not isinstance(entries, dict):
        return
    entries = {key: value for key, value in entries.items() if isinstance(key, str) and isinstance(value, str)}
    encoded = json.dumps(json.dumps(entries, ensure_ascii=True))
    context.add_init_script("""(() => {
        if (location.origin !== """ + json.dumps(ORIGIN) + """) return;
        const values = JSON.parse(""" + encoded + """);
        for (const [key, value] of Object.entries(values)) {
            if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key, value);
        }
    })();""")
