import json

from fastapi import Request

from app.core.config import settings
from app.core.errors import ApiError


def effective_scheme(request: Request) -> str:
    if settings.trust_proxy:
        forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if forwarded in ("http", "https"):
            return forwarded
    return request.url.scheme


def check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    expected = f"{effective_scheme(request)}://{request.url.netloc}"
    dev_origins = {item.strip() for item in settings.dev_origins.split(",") if item.strip()}
    if not origin or (origin != expected and origin not in dev_origins):
        raise ApiError(403, "请从工作台页面提交操作。")
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        raise ApiError(403, "不允许跨站提交。")


async def read_json(request: Request, limit: int = 250_000) -> object:
    content_type = request.headers.get("content-type", "").lower()
    if not content_type.startswith("application/json"):
        raise ApiError(415, "请使用 JSON 格式提交。")

    try:
        stated_length = int(request.headers.get("content-length") or 0)
    except ValueError:
        stated_length = 0
    if stated_length > limit:
        raise ApiError(413, "提交内容过大，请减少后重试。")

    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise ApiError(413, "提交内容过大，请减少后重试。")
        raw.extend(chunk)
    if not raw:
        raise ApiError(400, "提交内容不能为空。")

    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ApiError(400, "提交内容不是有效的 JSON。")
