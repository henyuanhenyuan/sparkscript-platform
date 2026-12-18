from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.model_settings import (
    model_settings,
    reset_model,
    save_autonomy,
    save_model_settings,
    test_connection,
)
from app.core.request import check_origin, read_json

router = APIRouter(tags=["model-settings"])
require_manage = auth.require_permission("user.manage")


class ModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, max_length=200)
    provider: Literal["ollama", "openai-compatible"] | None = None
    baseUrl: str | None = Field(default=None, max_length=500)
    apiKey: str | None = Field(default=None, max_length=500)
    chatModel: str | None = Field(default=None, max_length=200)
    embedModel: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def at_least_one(self):
        if not any(
            value is not None
            for value in (self.model, self.provider, self.baseUrl, self.apiKey, self.chatModel, self.embedModel)
        ):
            raise ValueError("请选择模型或填写模型服务配置")
        return self


class AutonomyIn(BaseModel):
    autonomy: str = Field(min_length=1, max_length=20)


@router.get("/model-settings")
async def get_model_settings(_: CurrentUser = Depends(require_manage)) -> dict:
    return await model_settings()


@router.put("/model-settings")
async def put_model_settings(request: Request, user: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    try:
        body = ModelIn.model_validate(await read_json(request, 20_000))
    except ValidationError:
        raise ApiError(400, "请选择模型或填写模型服务配置。")
    return await save_model_settings(user, body.model_dump(exclude_unset=True), auth.client_ip(request))


@router.post("/model-settings/test")
async def post_model_settings_test(request: Request, _: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    return await test_connection()


@router.put("/model-settings/autonomy")
async def put_autonomy(request: Request, user: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    try:
        body = AutonomyIn.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "AI 自主度不正确。")
    return await save_autonomy(user, body.autonomy, auth.client_ip(request))


@router.delete("/model-settings")
async def delete_model_settings(request: Request, user: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    return await reset_model(user, auth.client_ip(request))
