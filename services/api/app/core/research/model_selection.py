"""Research inference profiles, discovered independently of the RAG encoder."""
import asyncio
import json
from typing import Literal

from sqlalchemy import text

from app.core import integrations
from app.core.config import DEFAULT_STUDIO_API_URL, settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.model_settings import (
    SETTING_KEY, _config, _decrypt_key, _openai_root, _timestamp,
    available_models, effective_llm_config,
)

Mode = Literal["test", "api"]
KEY = "studio_model_selection"
LABELS = {"test": "本机模型（自动检测）", "api": integrations.BUILTINS[integrations.API_CHAT][0]}
DEFAULT_OPENAI_MODELS = ("gpt-4.1-mini", "gpt-4o-mini")
PROBE_FIELDS = ("provider", "baseUrl", "apiKey")


def _api_profile(saved: dict | None) -> dict:
    if saved is None:
        return {"baseUrl": "", "chatModel": "", "apiKey": "", "provider": "openai-compatible"}
    return {"baseUrl": saved["baseUrl"] if saved["enabled"] else "",
            "configuredBaseUrl": saved["baseUrl"], "chatModel": saved.get("model", ""),
            "apiKey": saved.get("apiKey", "") if saved["enabled"] else "",
            "provider": "openai-compatible", "enabled": saved["enabled"]}


async def api_config():
    return _api_profile(await integrations.get_connection(integrations.API_CHAT))


async def _profile_config(mode):
    if mode == "test":
        return await effective_llm_config()
    if mode == "api":
        return await api_config()
    raise ApiError(400, "模型模式不正确。")


async def active_mode() -> Mode:
    async with session_factory() as session:
        selected = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key"), {"key": KEY})).scalar_one_or_none()
    mode = settings.studio_model_mode if selected is None else selected
    if mode == "production":
        return "test"
    if mode not in LABELS:
        raise ApiError(503, "研究模型选择无效，请由管理员重新设置。")
    return mode


async def selection(*, probe: tuple[Mode, dict, dict] | None = None):
    config, api, mode = await asyncio.gather(effective_llm_config(), api_config(), active_mode())
    configs = [config, api]

    async def catalog_for(name, profile):
        if probe is not None:
            probed_mode, probed_config, catalog = probe
            if name == probed_mode and all(profile.get(field) == probed_config.get(field) for field in PROBE_FIELDS):
                return catalog
        return await available_models(profile)

    catalogs = await asyncio.gather(*(catalog_for(name, profile) for name, profile in zip(LABELS, configs)))
    profiles = []
    for name, profile, catalog in zip(LABELS, configs, catalogs):
        profiles.append({"mode": name, "label": LABELS[name], "model": profile["chatModel"],
            "configured": bool(profile["baseUrl"] and profile["chatModel"]),
            "baseUrl": profile.get("configuredBaseUrl", profile["baseUrl"]),
            "apiKeySet": bool(profile.get("apiKey")), "enabled": profile.get("enabled", True),
            "online": catalog["online"], "models": catalog["models"], "message": catalog.get("message", "")})
    return {"mode": mode, "embeddingModel": config["embedModel"], "profiles": profiles,
            "embedding": {"model": config["embedModel"], "baseUrl": config["baseUrl"],
                          "online": catalogs[0]["online"], "models": catalogs[0].get("embeddingModels", []),
                          "message": catalogs[0].get("message", ""), "dimensions": 1024}}


async def detect(mode: Mode, overrides: dict | None = None):
    config = dict(await _profile_config(mode))
    overrides = overrides or {}
    if overrides.get("baseUrl") is not None:
        base = integrations.validate_url(overrides["baseUrl"]).rstrip("/")
        if base != config["baseUrl"].rstrip("/"):
            config["apiKey"] = ""
        config["baseUrl"] = base
    if overrides.get("apiKey") is not None:
        config["apiKey"] = overrides["apiKey"].strip()
    return await available_models(config)


async def check_model(mode: Mode, model: str | None = None, *, config: dict | None = None, selected_only: bool = False):
    config = config or await _profile_config(mode)
    name = model or config["chatModel"]
    if not config["baseUrl"] or not name:
        raise ApiError(409, "请先配置该推理服务并选择模型。")
    catalog = await available_models(config, selected_name=name) if selected_only else await available_models(config)
    if not catalog["online"]:
        raise ApiError(503, catalog.get("message") or "无法读取模型服务清单，当前选择已保留。")
    if name not in {item["name"] for item in catalog["models"]}:
        raise ApiError(409, "服务尚未加载指定的对话模型，当前选择已保留。")
    return catalog


async def selected_model_ready():
    try:
        await check_model(await active_mode(), selected_only=True)
        return True
    except ApiError:
        return False


async def _write_mode(session, mode: Mode, user_id: str, ip: str) -> None:
    await session.execute(text("""
        INSERT INTO app_meta(key,value) VALUES (:key,:mode)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """), {"key": KEY, "mode": mode})
    await integrations.audit(session, user_id, ip, f"research_model_{mode}")


async def enable_api(api_key: str, user_id: str, ip: str) -> dict:
    key = integrations.identifier(integrations.API_CHAT)
    supplied = api_key.strip()
    new_encrypted = integrations.encrypt_credential(supplied) if supplied else ""
    async with session_factory() as session:
        saved = await integrations.read_record(session, key) or {}
    encrypted = new_encrypted or saved.get("encryptedKey", "")
    credential = supplied or _decrypt_key(encrypted)
    if not credential:
        raise ApiError(400, "请填写 API Key。")
    base = integrations.validate_url(saved.get("baseUrl") or settings.studio_api_base_url or DEFAULT_STUDIO_API_URL)
    probe_config = {"provider": "openai-compatible", "baseUrl": base, "apiKey": credential}
    catalog = await available_models(probe_config)
    if not catalog["online"]:
        raise ApiError(503, catalog["message"])
    names = [item["name"] for item in catalog["models"]]
    model = saved.get("model") or settings.studio_api_model.strip()
    if not model:
        choices = DEFAULT_OPENAI_MODELS if _openai_root(base) == DEFAULT_STUDIO_API_URL else names
        model = next((name for name in choices if name in names), "")
    if model not in names:
        raise ApiError(409, "该接口未提供可用的业务模型，请检查密钥权限或接口配置。")

    async with session_factory.begin() as session:
        if await integrations.lock_record(session, key) != saved:
            raise ApiError(409, "模型接口已变更，请刷新后再验证 API Key。")
        await integrations.write_record(session, key, {
            "id": integrations.API_CHAT, "name": saved.get("name") or LABELS["api"], "kind": "llm",
            "baseUrl": base, "model": model, "enabled": True, "encryptedKey": encrypted,
        })
        await _write_mode(session, "api", user_id, ip)
    return await selection(probe=("api", probe_config, catalog))


async def switch(mode: Mode, user_id: str, ip: str, model: str | None = None):
    config = await _profile_config(mode)
    name = (model if model is not None else config["chatModel"]).strip()
    if not name:
        raise ApiError(400, "请选择模型。")
    catalog = await check_model(mode, name, config=config)
    # Commit model and mode together, checking that the probed endpoint has not changed.
    profile_key = SETTING_KEY if mode == "test" else integrations.PREFIX + integrations.API_CHAT
    async with session_factory.begin() as session:
        raw = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key FOR UPDATE"),
                                     {"key": profile_key})).scalar_one_or_none()
        record = json.loads(raw) if raw is not None else None
        if mode == "test":
            current = _config(record or {})
        elif record is None:
            raise ApiError(409, "API 模型接口已被移除，请配置后重新检测。")
        else:
            current = _api_profile({**record, "apiKey": _decrypt_key(record.get("encryptedKey", ""))})
        if any(current.get(field) != config.get(field) for field in (*PROBE_FIELDS, "chatModel")):
            raise ApiError(409, "模型接口已变更，请重新检测后切换。")
        if name != config["chatModel"]:
            if mode == "test":
                payload = {**(record or {}), "chatModel": name, "model": name,
                           "updatedAt": _timestamp(), "updatedBy": user_id}
            else:
                payload = {**record, "model": name}
            params = {"key": profile_key, "value": json.dumps(payload, ensure_ascii=False), "previous": raw}
            statement = ("UPDATE app_meta SET value=:value WHERE key=:key AND value=:previous RETURNING key" if raw is not None else
                         "INSERT INTO app_meta(key,value) VALUES (:key,:value) ON CONFLICT DO NOTHING RETURNING key")
            if (await session.execute(text(statement), params)).scalar_one_or_none() is None:
                raise ApiError(409, "模型接口已变更，请重新检测后切换。")
        await _write_mode(session, mode, user_id, ip)
    return await selection(probe=(mode, config, catalog))