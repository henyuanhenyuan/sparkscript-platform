from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.research.model_selection import Mode, detect, enable_api, selection, switch
from app.core.request import check_origin, read_json

router = APIRouter(tags=["research model"])
admin = Depends(auth.require_permission("user.manage"))


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    model: str | None = Field(default=None, min_length=1, max_length=200)


class ModelDetection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Mode
    baseUrl: str | None = Field(default=None, max_length=1500)
    apiKey: str | None = Field(default=None, max_length=4096)


class ApiKeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apiKey: SecretStr = Field(max_length=4096)


@router.get("/research-model")
async def get_choice(_: CurrentUser = admin):
    return await selection()


@router.put("/research-model")
async def set_choice(request: Request, choice: ModelChoice, user: CurrentUser = admin):
    check_origin(request)
    return await switch(choice.mode, user.id, auth.client_ip(request), choice.model)


@router.put("/research-model/api-key")
async def set_api_key(request: Request, user: CurrentUser = admin):
    check_origin(request)
    try:
        config = ApiKeyInput.model_validate(await read_json(request, 16_384))
    except ValidationError as exc:
        raise ApiError(400, "请填写有效的 API Key。") from exc
    return await enable_api(config.apiKey.get_secret_value(), user.id, auth.client_ip(request))


@router.post("/research-model/detect")
async def detect_models(request: Request, choice: ModelDetection, _: CurrentUser = admin):
    check_origin(request)
    return await detect(choice.mode, choice.model_dump(exclude={"mode"}, exclude_none=True))