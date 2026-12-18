import asyncio
import base64
import hashlib
import json
import math
import re
from datetime import datetime, timezone

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text

from app.core import auth
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError

SETTING_KEY = "model_settings"
AUTONOMY_LEVELS = ("suggest", "draft", "auto")
DEFAULT_AUTONOMY = "draft"
PROVIDERS = ("ollama", "openai-compatible")


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def _load() -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"), {"key": SETTING_KEY}
            )
        ).mappings().first()
    if not row or not row["value"]:
        return {}
    try:
        data = json.loads(row["value"])
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _clean_base(value: str | None) -> str:
    return (value or "").strip().rstrip("/")


def _fernet() -> Fernet:
    secret = (settings.session_secret or "mcn-local-model-key").encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret).digest())
    return Fernet(key)


def _encrypt_key(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if len(settings.session_secret.strip()) < 32 or settings.session_secret.startswith("change-me"):
        raise ApiError(503, "请先配置独立的 SESSION_SECRET（至少 32 个字符），再保存接口密钥。")
    return "enc:" + _fernet().encrypt(value.encode()).decode()


def _decrypt_key(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    if not value.startswith("enc:"):
        return value
    try:
        return _fernet().decrypt(value[4:].encode()).decode()
    except (InvalidToken, ValueError):
        return ""


def _config(data: dict) -> dict:
    provider = str(data.get("provider") or "ollama").strip()
    if provider not in PROVIDERS:
        provider = "ollama"
    if provider == "ollama":
        base = _clean_base(data.get("baseUrl")) or _clean_base(settings.ollama_base_url)
    else:
        base = _clean_base(data.get("baseUrl")) or _clean_base(settings.vllm_base_url)
    chat_model = (
        str(data.get("chatModel") or data.get("model") or "").strip()
        or settings.local_model
    )
    embed_model = str(data.get("embedModel") or "").strip() or settings.embed_model
    return {
        "provider": provider,
        "baseUrl": base,
        "apiKey": _decrypt_key(str(data.get("apiKey") or "")),
        "chatModel": chat_model,
        "embedModel": embed_model,
    }


def _ollama_root(base: str) -> str:
    return base.rstrip("/").removesuffix("/v1")


def _openai_root(base: str) -> str:
    clean = base.rstrip("/")
    if re.search(r"/(?:v\d+(?:alpha\d*|beta\d*)?|openai)$", clean, re.I):
        return clean
    return f"{clean}/v1"


async def _probe_embedding_dimensions(client: httpx.AsyncClient, root: str, headers: dict[str, str], model: str) -> int | None:
    try:
        response = await client.post(f"{root}/embeddings", headers=headers,
                                     json={"model": model, "input": ["知识库嵌入模型检测"]})
        response.raise_for_status()
        sample, = response.json()["data"]
        vector = sample["embedding"]
        if sample["index"] == 0 and isinstance(vector, list) and vector and all(
            type(value) in (int, float) and math.isfinite(value) for value in vector
        ):
            return len(vector)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
        pass
    return None


async def effective_llm_config() -> dict:
    return _config(await _load())


async def effective_chat_config() -> dict:
    base_cfg = await effective_llm_config()
    try:
        from app.core.research.model_selection import active_mode, api_config
        if await active_mode() == "api":
            profile = await api_config()
            if profile.get("baseUrl") and profile.get("chatModel"):
                return {**base_cfg, **profile, "embedModel": base_cfg["embedModel"]}
    except Exception:  # noqa: BLE001 - fall back to base config if selection unavailable
        pass
    return base_cfg


async def effective_model() -> str:
    return (await effective_chat_config())["chatModel"]


async def effective_embed_model() -> str:
    return (await effective_llm_config())["embedModel"]


async def effective_autonomy() -> str:
    data = await _load()
    level = (data.get("aiAutonomy") or "").strip()
    return level if level in AUTONOMY_LEVELS else DEFAULT_AUTONOMY


async def worker_model_config() -> dict:
    return await effective_chat_config()


async def available_models(config: dict | None = None, *, selected_name: str | None = None) -> dict:
    config = config or await effective_llm_config()
    base = config["baseUrl"].rstrip("/")
    result = {"online": False, "models": [], "embeddingModels": [], "message": "尚未配置模型服务地址。"}
    if not base:
        return result
    provider = config["provider"]
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False, follow_redirects=False) as client:
            if provider == "ollama":
                base = _ollama_root(base)
                response = await client.get(f"{base}/api/tags")
                response.raise_for_status()
                items = response.json()["models"]
                limit = asyncio.Semaphore(6)

                def _ollama_matches(item_name: str, wanted: str) -> bool:
                    return item_name == wanted or (":" not in wanted and item_name == f"{wanted}:latest")

                async def describe(item):
                    async with limit:
                        try:
                            shown = await client.post(f"{base}/api/show", json={"model": item["name"]})
                            shown.raise_for_status()
                            data = shown.json()
                            capabilities = data.get("capabilities")
                            info = data.get("model_info") or {}
                            dimensions = next((v for k, v in info.items()
                                               if k.endswith(".embedding_length") and isinstance(v, int)), None)
                            return item, capabilities, dimensions
                        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                            return item, None, None

                described = await asyncio.gather(*(describe(item) for item in items
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
                    and (selected_name is None or _ollama_matches(item["name"].strip(), selected_name))))
                chat, embeddings = {}, {}
                for item, capabilities, dimensions in described:
                    name = item["name"].strip()
                    row = {"name": name, "size": int(item.get("size") or 0),
                           "modifiedAt": item.get("modified_at") or ""}
                    if capabilities is None:
                        lowered = name.lower()
                        leaf = lowered.rsplit("/", 1)[-1]
                        is_embed = ("embed" in leaf or "minilm" in leaf
                                    or leaf.startswith(("bge-", "bge:", "e5-", "multilingual-e5", "gte-")))
                        if is_embed:
                            embeddings[name] = {**row, "dimensions": dimensions}
                        else:
                            chat[name] = row
                            if selected_name is not None and ":" not in selected_name and name == f"{selected_name}:latest":
                                chat[selected_name] = {**row, "name": selected_name}
                    else:
                        if "completion" in capabilities:
                            chat[name] = row
                            if selected_name is not None and ":" not in selected_name and name == f"{selected_name}:latest":
                                chat[selected_name] = {**row, "name": selected_name}
                        if "embedding" in capabilities:
                            embeddings[name] = {**row, "dimensions": dimensions}
            else:
                headers = {}
                if config.get("apiKey"):
                    headers["Authorization"] = f"Bearer {config['apiKey']}"
                root = _openai_root(base)
                response = await client.get(f"{root}/models", headers=headers)
                response.raise_for_status()
                data = response.json()
                items = data.get("data", data.get("models"))
                if not isinstance(items, list):
                    raise ValueError("Invalid model catalog")
                chat, embeddings = {}, {}
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("id") or item.get("name") or "").strip()
                    if not name or (selected_name is not None and name != selected_name):
                        continue
                    row = {"name": name, "size": 0, "modifiedAt": ""}
                    lowered = name.lower()
                    leaf = lowered.rsplit("/", 1)[-1]
                    if "rerank" in leaf:
                        continue
                    if "embed" in leaf or "minilm" in leaf or leaf.startswith(("bge-", "bge:", "e5-", "multilingual-e5", "gte-")):
                        embeddings[name] = {**row, "dimensions": None}
                    elif not any(part in lowered for part in
                                 ("dall-e", "whisper", "tts-", "moderation", "gpt-image", "sora-", "transcribe", "realtime")):
                        chat[name] = row
                # Some gateways serve embeddings through a separate backend and omit them from /models.
                embed_model = config.get("embedModel")
                if selected_name is None and embed_model and embed_model not in embeddings and embed_model not in chat:
                    dimensions = await _probe_embedding_dimensions(client, root, headers, embed_model)
                    if dimensions is not None:
                        embeddings[embed_model] = {"name": embed_model, "size": 0, "modifiedAt": "", "dimensions": dimensions}
    except httpx.HTTPStatusError as exc:
        result["message"] = ("接口鉴权失败，请检查 API Key。" if exc.response.status_code in (401, 403)
                             else f"模型服务返回 HTTP {exc.response.status_code}，请检查服务地址。")
        return result
    except httpx.TimeoutException:
        return {**result, "message": "检测模型超时，请确认服务已启动后重试。"}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return {**result, "message": "无法读取模型清单，请检查服务地址及响应格式。"}
    models = sorted(chat.values(), key=lambda item: item["name"])
    embedding_models = sorted(embeddings.values(), key=lambda item: item["name"])
    return {"online": True, "models": models, "embeddingModels": embedding_models,
            "message": f"检测到 {len(models)} 个对话模型、{len(embedding_models)} 个嵌入模型。"}


async def model_settings() -> dict:
    data = await _load()
    config = _config(data)
    saved = str(data.get("chatModel") or data.get("model") or "").strip()
    result = {
        "current": saved or config["chatModel"],
        "source": "db" if saved else "env",
        "embedModel": config["embedModel"],
        "autonomy": await effective_autonomy(),
        "provider": config["provider"],
        "baseUrl": config["baseUrl"],
        "chatModel": config["chatModel"],
        "apiKeySet": bool(config["apiKey"]),
        "available": await available_models(config),
    }
    if data.get("updatedAt"):
        result["updatedAt"] = data["updatedAt"]
    if data.get("updatedBy"):
        result["updatedBy"] = data["updatedBy"]
    return result


async def _upsert(payload: dict, expected: dict) -> None:
    value = json.dumps(payload, ensure_ascii=False)
    async with session_factory() as session:
        statement = """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                WHERE CAST(app_meta.value AS jsonb)=CAST(:expected AS jsonb) RETURNING key
                """
        if expected:
            statement = """UPDATE app_meta SET value=:value WHERE key=:key
                           AND CAST(value AS jsonb)=CAST(:expected AS jsonb) RETURNING key"""
        changed = (await session.execute(
            text(statement),
            {"key": SETTING_KEY, "value": value, "expected": json.dumps(expected, ensure_ascii=False)},
        )).scalar_one_or_none()
        if not changed:
            raise ApiError(409, "模型设置已变更，请刷新后再保存。")
        await session.commit()


async def save_model_settings(user: CurrentUser, body: dict, ip: str) -> dict:
    existing = await _load()
    data = dict(existing)
    provider = body.get("provider")
    if provider is not None:
        provider = str(provider).strip()
        if provider not in PROVIDERS:
            raise ApiError(400, "模型服务类型不正确。")
        data["provider"] = provider
    active_provider = str(data.get("provider") or "ollama")

    if body.get("baseUrl") is not None:
        cleaned = _clean_base(str(body.get("baseUrl")))
        if cleaned:
            from app.core.integrations import validate_url
            cleaned = _clean_base(validate_url(cleaned))
        data["baseUrl"] = cleaned

    if body.get("apiKey") is not None:
        data["apiKey"] = _encrypt_key(str(body.get("apiKey")).strip())
    else:
        previous, current = _config(existing), _config(data)
        if (previous["baseUrl"], previous["provider"]) != (current["baseUrl"], current["provider"]):
            data.pop("apiKey", None)

    if body.get("embedModel") is not None:
        embed = str(body.get("embedModel")).strip()
        if embed:
            data["embedModel"] = embed
        else:
            data.pop("embedModel", None)

    chat = body.get("chatModel")
    alias_model = body.get("model")
    if chat is None and alias_model is not None:
        chat = alias_model
    if chat is not None:
        name = str(chat).strip()
        if not name:
            raise ApiError(400, "请填写模型名称。")
        if (
            alias_model is not None
            and body.get("chatModel") is None
            and active_provider == "ollama"
            and body.get("baseUrl") is None
        ):
            available = await available_models({**_config(data), "provider": "ollama"})
            if not available["online"]:
                raise ApiError(503, "无法连接本地模型服务。")
            if name not in {item["name"] for item in available["models"]}:
                raise ApiError(400, "该模型未安装。")
        data["chatModel"] = name
        if alias_model is not None:
            data["model"] = name

    from app.core.knowledge import _embed_many, _embedding_space
    new_cfg = _config(data)
    old_cfg = _config(existing)
    space_changed = _embedding_space(new_cfg) != _embedding_space(old_cfg)
    if space_changed:
        await _embed_many(["知识库嵌入模型检测"], new_cfg)

    data["updatedAt"] = _timestamp()
    data["updatedBy"] = user.name
    await _upsert(data, existing)
    if space_changed:
        from app.core import knowledge_sync
        knowledge_sync.touch("model_settings")
    await auth.log_auth(user.id, "model_change", ip)
    return await model_settings()


async def save_model(user: CurrentUser, model: str, ip: str) -> dict:
    """Backward-compatible entry for PUT /model-settings {"model": ...}."""
    return await save_model_settings(user, {"model": model}, ip)


async def save_autonomy(user: CurrentUser, level: str, ip: str) -> dict:
    level = (level or "").strip()
    if level not in AUTONOMY_LEVELS:
        raise ApiError(400, "AI 自主度不正确。")
    existing = await _load()
    payload = {**existing, "aiAutonomy": level, "updatedAt": _timestamp(), "updatedBy": user.name}
    await _upsert(payload, existing)
    await auth.log_auth(user.id, "ai_autonomy_change", ip)
    return await model_settings()


async def test_connection() -> dict:
    config = await effective_llm_config()
    base = config["baseUrl"]
    if not base:
        return {"online": False, "message": "尚未配置模型服务地址。"}
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False, follow_redirects=False) as client:
            if config["provider"] == "ollama":
                response = await client.get(f"{_ollama_root(base)}/api/tags")
                if response.status_code != 200:
                    return {
                        "online": False,
                        "message": f"Ollama 返回 HTTP {response.status_code}，请检查服务地址。",
                    }
                names = [
                    str(item.get("name"))
                    for item in response.json().get("models", [])
                    if item.get("name")
                ]
            else:
                headers = {}
                if config.get("apiKey"):
                    headers["Authorization"] = f"Bearer {config['apiKey']}"
                response = await client.get(f"{_openai_root(base)}/models", headers=headers)
                if response.status_code == 401:
                    return {"online": False, "message": "接口鉴权失败，请检查 API Key。"}
                if response.status_code != 200:
                    return {
                        "online": False,
                        "message": f"模型服务返回 HTTP {response.status_code}。",
                    }
                data = response.json()
                names = [
                    str(item.get("id") or item.get("name"))
                    for item in (data.get("data") or data.get("models") or [])
                    if item.get("id") or item.get("name")
                ]
    except httpx.TimeoutException:
        return {"online": False, "message": "连接模型服务超时。"}
    except Exception:  # noqa: BLE001 - report any transport failure as offline
        return {"online": False, "message": "无法连接模型服务，请检查服务地址与网络状态。"}
    return {
        "online": True,
        "message": f"连接成功，发现 {len(names)} 个模型。",
        "models": names,
    }


async def reset_model(user: CurrentUser, ip: str) -> dict:
    async with session_factory() as session:
        await session.execute(text("DELETE FROM app_meta WHERE key = :key"), {"key": SETTING_KEY})
        await session.commit()
    await auth.log_auth(user.id, "model_reset", ip)
    from app.core import knowledge_sync
    knowledge_sync.touch("model_settings")
    return await model_settings()
