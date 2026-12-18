"""Provider-neutral chat and embedding calls.

Ollama is the default local provider; an OpenAI-compatible endpoint can be
configured instead. Callers only pass messages/texts, never provider details.
"""

import asyncio
import logging
import re

import httpx

from app.core.errors import ApiError
from app.core.model_settings import _ollama_root, _openai_root, effective_llm_config

log = logging.getLogger(__name__)
CHAT_TIMEOUT = 300.0
EMBED_TIMEOUT = 60.0
EMBED_LEGACY_CONCURRENCY = 6

_client: httpx.AsyncClient | None = None


class ToolCallingUnavailable(Exception):
    """The provider declined a request that includes function definitions."""


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
            trust_env=False,
            follow_redirects=False,
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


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


def strip_think(text: str) -> str:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text)
    if "</think>" in cleaned:
        cleaned = cleaned.rsplit("</think>", 1)[-1]
    return cleaned.strip()


def _require_config(config: dict) -> None:
    if not config.get("baseUrl"):
        raise ApiError(503, "模型服务未配置。")
    if not config.get("chatModel"):
        raise ApiError(503, "尚未配置对话模型。")


async def chat(messages: list[dict], json_mode: bool = False, timeout: float = CHAT_TIMEOUT) -> str:
    content = message_text(await chat_message(messages, json_mode=json_mode, timeout=timeout))
    if not content:
        raise ApiError(502, "模型没有返回内容，请稍后重试。")
    return content


def message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        raw = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return strip_think(raw)
    return strip_think(content) if isinstance(content, str) else ""


async def chat_message(
    messages: list[dict],
    *,
    config: dict | None = None,
    json_mode: bool = False,
    tools: list[dict] | None = None,
    timeout: float = CHAT_TIMEOUT,
) -> dict:
    if config is None:
        config = await effective_chat_config()
    _require_config(config)
    provider = config["provider"]
    base = config["baseUrl"].rstrip("/")
    model = config["chatModel"]
    client = _http()
    try:
        if provider == "ollama":
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
                "think": False,
                "options": {"temperature": 0.3, "num_ctx": 16384},
            }
            if json_mode:
                payload["format"] = "json"
            url = f"{_ollama_root(base)}/api/chat"
            headers = {}
        else:
            headers = {"Content-Type": "application/json"}
            if config.get("apiKey"):
                headers["Authorization"] = f"Bearer {config['apiKey']}"
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.3,
            }
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            url = f"{_openai_root(base)}/chat/completions"
        if tools:
            payload["tools"] = tools
        response = await client.post(url, json=payload, headers=headers, timeout=timeout)
        if provider == "ollama" and response.status_code == 400 and "think" in payload:
            fallback_payload = {k: v for k, v in payload.items() if k != "think"}
            response = await client.post(url, json=fallback_payload, headers=headers, timeout=timeout)
        if tools and response.status_code in (400, 404, 422, 501):
            raise ToolCallingUnavailable()
        response.raise_for_status()
        data = response.json()
        if provider == "ollama":
            message = data.get("message")
        else:
            choices = data.get("choices") or []
            message = choices[0].get("message") if choices else None
    except (ApiError, ToolCallingUnavailable):
        raise
    except Exception as error:  # noqa: BLE001 - surface any transport/model failure as 503
        log.warning("LLM chat request failed: %s: %s", type(error).__name__, error)
        raise ApiError(503, f"模型暂不可用（{type(error).__name__}），请稍后重试。") from error
    if not isinstance(message, dict) or not (message_text(message) or message.get("tool_calls")):
        raise ApiError(502, "模型没有返回内容，请稍后重试。")
    return message


async def embed(texts: list[str], *, config: dict | None = None) -> list[list[float]]:
    if config is None:
        config = await effective_llm_config()
    if not config.get("baseUrl"):
        raise ApiError(503, "模型服务未配置。")
    if not config.get("embedModel"):
        raise ApiError(503, "尚未配置嵌入模型。")
    provider = config["provider"]
    base = config["baseUrl"].rstrip("/")
    model = config["embedModel"]
    values = list(texts)
    if not values:
        return []
    client = _http()
    try:
        if provider == "ollama":
            ollama_base = _ollama_root(base)
            response = await client.post(
                f"{ollama_base}/api/embed", json={"model": model, "input": values}, timeout=EMBED_TIMEOUT,
            )
            if response.status_code == 404:
                try:
                    err_body = response.json()
                except ValueError:
                    err_body = {}
                if isinstance(err_body, dict) and "not found" in str(err_body.get("error") or "").lower():
                    raise ApiError(503, f"嵌入模型 {model} 未安装或不可用。")
            if response.status_code not in (404, 405):
                response.raise_for_status()
                vectors = response.json().get("embeddings")
                if not isinstance(vectors, list) or len(vectors) != len(values):
                    raise ApiError(503, "嵌入模型返回的向量数量不正确。")
                return vectors

            semaphore = asyncio.Semaphore(EMBED_LEGACY_CONCURRENCY)

            async def embed_one(value: str) -> list[float]:
                async with semaphore:
                    response = await client.post(
                        f"{ollama_base}/api/embeddings",
                        json={"model": model, "prompt": value},
                        timeout=EMBED_TIMEOUT,
                    )
                    response.raise_for_status()
                    vector = response.json().get("embedding")
                    if not isinstance(vector, list):
                        raise ApiError(503, "嵌入模型返回的向量格式不正确。")
                    return vector

            return list(await asyncio.gather(*(embed_one(value) for value in values)))
        headers = {"Content-Type": "application/json"}
        if config.get("apiKey"):
            headers["Authorization"] = f"Bearer {config['apiKey']}"
        response = await client.post(
            f"{_openai_root(base)}/embeddings",
            json={"model": model, "input": values},
            headers=headers,
            timeout=EMBED_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()
        items = sorted(data.get("data") or [], key=lambda item: int(item.get("index", -1)))
        if [item.get("index") for item in items] != list(range(len(values))):
            raise ApiError(503, "嵌入模型返回的向量索引不正确。")
        vectors = [item.get("embedding") for item in items]
        if len(vectors) != len(values) or any(not isinstance(vector, list) for vector in vectors):
            raise ApiError(503, "嵌入模型返回的向量数量不正确。")
        return vectors
    except ApiError:
        raise
    except Exception as error:  # noqa: BLE001 - surface any transport/model failure as 503
        log.warning("LLM embed request failed: %s: %s", type(error).__name__, error)
        raise ApiError(503, f"嵌入模型暂不可用（{type(error).__name__}），请稍后重试。") from error
