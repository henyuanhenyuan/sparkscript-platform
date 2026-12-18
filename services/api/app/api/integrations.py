from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth, integrations
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json

router = APIRouter(prefix="/integrations", tags=["integrations"])
manager = Depends(auth.require_permission("user.manage"))


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["llm", "source", "http"]
    baseUrl: str = Field(max_length=1500)
    model: str = Field(default="", max_length=180)
    apiKey: str = Field(default="", max_length=4096)
    enabled: bool = Field(strict=True)


@router.get("")
async def list_connections(_: CurrentUser = manager):
    return {"connections": await integrations.listing()}


@router.put("/{connection_id}")
async def save(connection_id: str, request: Request, user: CurrentUser = manager):
    check_origin(request)
    try:
        args = Connection.model_validate(await read_json(request, 16_384))
    except ValidationError as exc:
        raise ApiError(400, "请检查接口名称、地址、类型和启用状态。") from exc
    return {"connection": await integrations.save(connection_id, args.model_dump(exclude_unset=True),
                                                 user.id, auth.client_ip(request))}


@router.delete("/{connection_id}")
async def delete(connection_id: str, request: Request, user: CurrentUser = manager):
    check_origin(request)
    await integrations.remove(connection_id, user.id, auth.client_ip(request))
    return {"deleted": True}


@router.post("/{connection_id}/test")
async def test(connection_id: str, request: Request, _: CurrentUser = manager):
    check_origin(request)
    return await integrations.test_saved(connection_id)
