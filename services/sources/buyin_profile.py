"""Resolve one operator-authorized Buyin browser profile afresh for each request."""

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit


PROJECT_ROOT=Path(__file__).resolve().parent.parent.parent


def auth_directory(explicit_state=""):
    configured=os.getenv("BUYIN_AUTH_DIR","").strip()
    if configured:
        path=Path(configured)
        return path if path.is_absolute() else PROJECT_ROOT/path
    if explicit_state:
        return Path(explicit_state).parent
    return PROJECT_ROOT/"var"/"buyin"


def official_report(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return (parts.scheme == "https" and not parts.username and not parts.password and parts.port in (None,443)
                and (host == "buyin.jinritemai.com" or host.endswith(".buyin.jinritemai.com")))
    except (TypeError,ValueError):
        return False


def valid_template(template):
    if not official_report(template) or len(template)>4096:
        return False
    placeholders = re.findall(r"\{([^{}]*)\}",template)
    return bool(placeholders) and set(placeholders) <= {"productId","productUrl"}


def _read(path, limit):
    if not path or not path.is_file():
        return ""
    with path.open("rb") as file:
        data=file.read(limit+1)
    return data.decode("utf-8-sig") if len(data)<=limit else ""


def _platform(host):
    domain=(host or "").lower().strip(".")
    return any(domain==base or domain.endswith("."+base) for base in ("jinritemai.com","douyin.com"))


def task_sku(task):
    ids = set()
    urls = (task.get("productUrl"), task.get("resolvedUrl") or task.get("resolvedProductUrl"))
    for index, url in enumerate(urls):
        if not url:
            continue
        try:
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
                return None
            host = parts.hostname or ""
            if (index == 0 and (host in ("douyin.com", "iesdouyin.com") or host.endswith((".douyin.com", ".iesdouyin.com")))
                    and re.fullmatch(r"/(?:share/)?video/[0-9]{1,32}/?", parts.path)):
                continue
            if not _platform(host):
                return None
            trade = parts.hostname == "haohuo.jinritemai.com" and parts.path in {
                "/ecommerce/trade/detail/index.html", "/views/product/item2"}
            for key, value in parse_qsl(parts.query):
                if (key in {"product_id", "productId"} or trade and key == "id") and re.fullmatch(r"[0-9]{1,32}",value):
                    ids.add(value)
            match = re.search(r"/(?:product|item)/(?:detail/)?([0-9]{1,32})(?:/|$)",parts.path)
            if match:
                ids.add(match[1])
        except (ValueError, TypeError):
            return None
    return next(iter(ids)) if len(ids) == 1 else None


def _state_ready(state):
    try:
        data=json.loads(_read(state,8_000_000))
        if not isinstance(data,dict):
            return False
        now=time.time()
        for cookie in data.get("cookies") or []:
            if not isinstance(cookie,dict) or not cookie.get("value") or not _platform(cookie.get("domain")):
                continue
            expires=cookie.get("expires",-1)
            if isinstance(expires,(float,int)) and (expires == -1 or expires > now):
                return True
        for origin in data.get("origins") or []:
            if not isinstance(origin,dict):
                continue
            address=urlsplit(origin.get("origin",""))
            if address.scheme=="https" and _platform(address.hostname) and any(
                isinstance(item,dict) and item.get("value") for item in origin.get("localStorage") or []
            ):
                return True
    except (OSError,UnicodeError,ValueError,TypeError,AttributeError):
        pass
    return False


@dataclass(frozen=True)
class BrowserProfile:
    template: str = ""
    state: Path | None = None
    product_id: str = ""
    report_url: str = ""
    login_state: Path | None = None

    def capabilities(self, sku=None):
        fixed = bool(re.fullmatch(r"[0-9]{1,32}", self.product_id) and official_report(self.report_url)
                     and len(self.report_url) <= 4096 and "{" not in self.report_url and "}" not in self.report_url)
        matched = fixed and self.product_id == sku
        # The login helper has already confirmed these two private files. Their contents are not needed for a status query.
        state = _saved_state(self.state) if fixed else _state_ready(self.state)
        template = valid_template(self.template)
        return {"ready": state and (template or matched), "hasSession": state or _saved_state(self.login_state),
                "hasTemplate": template, "needsProductId": template and "{productId}" in self.template,
                "hasProductBinding": fixed, "productMatches": matched}


def _saved_state(path):
    try:
        return bool(path and path.is_file() and 0 < path.stat().st_size <= 8_000_000)
    except OSError:
        return False


def _pointed_directory(root, pointer, directory):
    try:
        selector = json.loads(_read(root / pointer, 4096))
        name = selector.get("profile") if isinstance(selector, dict) else None
        if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", name):
            base = (root / directory / name).resolve()
            if base.parent == (root / directory).resolve() and base.is_relative_to(root.resolve()):
                return base
    except (OSError, UnicodeError, ValueError, RuntimeError):
        pass
    return None


def _file(base, name):
    if base is None:
        return None
    path = (base / name).resolve()
    return path if path.parent == base else None


def profile():
    explicit_url=os.environ.get("RPA_BUYIN_URL","").strip()
    explicit_state=os.environ.get("RPA_BUYIN_STATE","").strip()
    root=auth_directory(explicit_state)
    login_state = _file(_pointed_directory(root, "login.json", "sessions"), "storage-state.json")
    if explicit_url:
        return BrowserProfile(explicit_url,Path(explicit_state) if explicit_state else root/"storage-state.json",
                              login_state=login_state)
    base = _pointed_directory(root, "active.json", "profiles")
    try:
        if base:
            state = _file(base, "storage-state.json")
            fixed = _read(_file(base, "report-binding.json"), 8192)
            if fixed:
                binding = json.loads(fixed)
                if isinstance(binding, dict) and binding.get("mode") == "product" and all(
                    isinstance(binding.get(k), str) for k in ("productId", "reportUrl")):
                    return BrowserProfile("", state, binding["productId"], binding["reportUrl"], login_state)
                return BrowserProfile(login_state=login_state)
            return BrowserProfile(_read(_file(base, "report-url.txt"),8192).strip(),state,login_state=login_state)
    except (OSError,UnicodeError,ValueError,RuntimeError):
        pass
    return BrowserProfile("",Path(explicit_state) if explicit_state else None,login_state=login_state)
