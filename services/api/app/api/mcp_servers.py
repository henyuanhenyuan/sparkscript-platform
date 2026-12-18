import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import AfterValidator, AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from app.core import auth, mcp_registry as registry, rbac
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.mcp_client import async_safe_url, list_tools
from app.core.request import check_origin, read_json

router = APIRouter(tags=["mcp-servers"])
_URL = TypeAdapter(AnyHttpUrl)


def _http_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ValueError("地址必须以 http:// 或 https:// 开头")
    _URL.validate_python(value)
    return value


McpName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
McpUrl = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500), AfterValidator(_http_url)]


async def require_manage(request: Request) -> CurrentUser:
    user = await auth.require_user(request)
    if not (
        await rbac.allowed(user.id, "mcp.manage")
        or await rbac.allowed(user.id, "user.manage")
    ):
        raise ApiError(403, "没有执行此操作的权限。")
    return user


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class McpServerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, max_length=100)
    name: McpName
    url: McpUrl
    token: str = Field(default="", max_length=256)
    note: str = Field(default="", max_length=500)
    enabled: bool = True

class McpServerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: McpName | None = None
    url: McpUrl | None = None
    token: str | None = Field(default=None, max_length=256)
    note: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None

    @model_validator(mode="after")
    def at_least_one(self):
        if not self.model_fields_set:
            raise ValueError("至少提供一个要修改的字段")
        return self


def _public(server: dict) -> dict:
    return {
        "id": server.get("id"),
        "name": server.get("name"),
        "url": server.get("url"),
        "note": server.get("note") or "",
        "enabled": bool(server.get("enabled", True)),
        "tokenSet": bool(server.get("encryptedToken")),
        "status": server.get("status") or "unknown",
        "tools": server.get("tools") or [],
    }


@router.get("/mcp-servers")
async def mcp_servers_list(_: CurrentUser = Depends(require_manage)) -> dict:
    servers = await registry.servers()
    return {"servers": [_public(server) for server in servers], "reserved": False}


@router.post("/mcp-servers", status_code=201)
async def mcp_servers_create(request: Request, _: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    try:
        body = McpServerIn.model_validate(await read_json(request, 20_000))
    except ValidationError:
        raise ApiError(400, "MCP 服务内容格式不正确。")
    now = _now()
    async with registry.edit_servers() as servers:
        if body.id:
            server = registry.lookup(servers, body.id)
        else:
            server = {"id": f"mcp_{uuid.uuid4().hex[:12]}", "status": "unknown", "createdAt": now}
            servers.append(server)
        data = body.model_dump()
        # The older POST editor sends an empty password to mean “keep existing”.
        if body.id and not body.token.strip():
            data.pop("token", None)
        registry.update(server, {**data, "updatedAt": now})
    return {"server": _public(server)}


@router.patch("/mcp-servers/{server_id}")
async def mcp_servers_update(
    server_id: str, request: Request, _: CurrentUser = Depends(require_manage)
) -> dict:
    check_origin(request)
    try:
        body = McpServerPatch.model_validate(await read_json(request, 20_000))
    except ValidationError:
        raise ApiError(400, "MCP 服务内容格式不正确。")
    data = body.model_dump(exclude_unset=True)
    async with registry.edit_servers() as servers:
        existing = registry.lookup(servers, server_id)
        registry.update(existing, {**data, "updatedAt": _now()})
    return {"server": _public(existing)}


@router.delete("/mcp-servers/{server_id}")
async def mcp_servers_delete(
    server_id: str, request: Request, _: CurrentUser = Depends(require_manage)
) -> dict:
    check_origin(request)
    async with registry.edit_servers() as servers:
        servers.remove(registry.lookup(servers, server_id))
    return {"deleted": server_id}


@router.post("/mcp-servers/{server_id}/test")
async def mcp_servers_test(
    server_id: str, request: Request, _: CurrentUser = Depends(require_manage)
) -> dict:
    check_origin(request)
    server = registry.lookup(await registry.servers(), server_id)
    token = registry.token_for(server)
    online = False
    message = ""
    tools: list[dict] = []
    try:
        url = await async_safe_url(str(server.get("url")))
        tools = await list_tools(url, token)
        online = True
        message = f"已连接，发现 {len(tools)} 个工具。"
    except ApiError as error:
        message = error.message
    except Exception:  # External errors may contain authentication headers.
        message = "MCP 握手失败，请检查地址、授权与服务状态。"
    async with registry.edit_servers() as servers:
        current = registry.lookup(servers, server_id)
        if any(current.get(k) != server.get(k) for k in ("url", "encryptedToken", "enabled")):
            raise ApiError(409, "MCP 配置在测试期间已更改，请重新测试。")
        current.update(status="online" if online else "offline", checkedAt=_now(), tools=tools)
    return {"online": online, "message": message, "tools": tools}
