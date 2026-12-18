"""Shared LangChain adapter for local tool-calling inference."""

import json
from collections.abc import Awaitable, Callable

import httpx
from langchain_core.exceptions import OutputParserException
from ollama import ResponseError
from openai import APIConnectionError, APIStatusError, APITimeoutError, LengthFinishReasonError
from pydantic import ValidationError

from app.core.errors import ApiError
from app.core.llm import _http, _openai_root
from app.core.model_settings import effective_llm_config

Progress = Callable[[str, dict], Awaitable[None]]


async def emit(progress: Progress | None, stage: str, **data):
    if progress is not None:
        await progress(stage, data)


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


_OLLAMA_CACHE: dict[tuple, object] = {}


def _ollama_chat(config, *, context: int, output_limit: int):
    from langchain_ollama import ChatOllama

    base = config["baseUrl"].rstrip("/").removesuffix("/v1")
    model_name = config["chatModel"]
    key = config.get("apiKey") or ""
    cache_key = (base, model_name, key, context, output_limit)
    cached = _OLLAMA_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if len(_OLLAMA_CACHE) >= 16:
        _OLLAMA_CACHE.clear()
    headers = {"Authorization": "Bearer " + key} if key else {}
    instance = ChatOllama(
        base_url=base, model=model_name,
        temperature=0, reasoning=False, num_ctx=context, num_predict=output_limit,
        client_kwargs={"timeout": 90, "headers": headers, "trust_env": False},
    )
    _OLLAMA_CACHE[cache_key] = instance
    return instance


async def _chat_model():
    from langchain_openai import ChatOpenAI
    from app.core.research.model_selection import active_mode, api_config

    mode = await active_mode()
    if mode == "api":
        profile = await api_config()
        base, name, key = profile["baseUrl"], profile["chatModel"], profile["apiKey"]
        if not base or not name:
            raise ApiError(503, "请在模型设置页填写 API 服务地址并选择模型。")
    elif mode == "test":
        config = await effective_llm_config()
        base, name, key = config.get("baseUrl"), config.get("chatModel"), config.get("apiKey")
        if not base or not name:
            raise ApiError(503, "请配置本机推理服务的地址与模型。")
        if config["provider"] == "ollama":
            # Ollama's OpenAI-compatible request uses the model's default context.
            return _ollama_chat(config, context=8192, output_limit=2048)
    else:
        raise ApiError(503, "工作流模型模式无效，请重新选择模型。")
    return ChatOpenAI(
        base_url=_openai_root(base), model=name,
        api_key=key or "local", temperature=0, timeout=120, max_retries=1, http_async_client=_http(),
    )


async def analysis_model():
    from app.core.research.model_selection import active_mode

    if await active_mode()=="test":
        config=await effective_llm_config()
        base, name=config.get("baseUrl"), config.get("chatModel")
        if config["provider"]=="ollama" and base and name:
            return _ollama_chat(config, context=4096, output_limit=760)
    return await _chat_model()


async def _call(runnable, messages):
    try:
        value = await runnable.ainvoke(messages)
    except ApiError:
        raise
    except (APITimeoutError, httpx.TimeoutException, TimeoutError) as exc:
        raise _model_error("model_timeout", "等待模型回复超时。请确认推理服务空闲后在当前任务重试。") from exc
    except (APIConnectionError, httpx.NetworkError, ConnectionError) as exc:
        raise _model_error("model_unreachable", "无法连接模型服务。请到模型设置检查服务是否在线，再在当前任务重试。") from exc
    except (APIStatusError, httpx.HTTPStatusError, ResponseError) as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else exc.status_code
        diagnostics = {
            400: ("model_request_rejected", "模型服务拒绝本次请求。请确认模型支持所需的结构化回复或工具调用，再重试。"),
            401: ("model_authorization", "模型服务未通过授权。请到模型设置核对接口权限，再重试。"),
            403: ("model_authorization", "模型服务未通过授权。请到模型设置核对接口权限，再重试。"),
            404: ("model_not_found", "模型服务找不到所选模型。请到模型设置核对服务地址和模型，再重试。"),
            429: ("model_busy", "模型服务触发限流。请稍后在当前任务重试。"),
        }
        code, message = diagnostics.get(status, ("model_service_error", "模型服务未能完成请求。请检查服务状态后重试。"))
        raise _model_error(code, message) from exc
    except LengthFinishReasonError as exc:
        raise _output_limit() from exc
    except (OutputParserException, ValidationError) as exc:
        raise _model_error("model_invalid_output", "已收到模型回复，但无法读取所需字段。请重试当前任务。") from exc
    except Exception as exc:
        raise _model_error("model_call_failed", "模型调用未完成。请检查模型设置后在当前任务重试。") from exc

    if isinstance(value, dict) and {"raw", "parsed", "parsing_error"} <= value.keys():
        raw = value["raw"]
        metadata = raw.response_metadata
        if metadata.get("finish_reason") == "length" or metadata.get("done_reason") == "length":
            raise _output_limit() from value["parsing_error"]
        if value["parsing_error"] is not None:
            raise _model_error("model_invalid_output", "已收到模型回复，但无法读取所需字段。请重试当前任务。") from value["parsing_error"]
        value = value["parsed"]
    if value is None:
        raise _model_error("model_empty_output", "模型未返回所需内容。请确认所选模型可用后在当前任务重试。")
    return value


def _model_error(code, message):
    return ApiError(502, message, {"code": code})


def _output_limit():
    return _model_error("model_output_limit", "模型回复达到输出限制，结果未写入。请重试当前任务，或在模型设置选择上下文更充足的模型。")


def _structured(model, schema):
    return model.with_structured_output(schema, method="json_schema", include_raw=True)
