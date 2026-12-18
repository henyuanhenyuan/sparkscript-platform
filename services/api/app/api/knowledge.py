from fastapi import APIRouter, Depends, Request

from app.core import auth, rbac
from app.core.auth import CurrentUser
from app.core.knowledge import kinds_for_permissions, rebuild_knowledge, search_knowledge
from app.core.request import check_origin

router = APIRouter(tags=["knowledge"])
require_read = auth.require_permission("knowledge.read")
require_manage = auth.require_permission("knowledge.manage")


@router.get("/knowledge")
async def knowledge_search(
    request: Request,
    user: CurrentUser = Depends(require_read),
) -> dict:
    requested_limit = request.query_params.get("limit")
    try:
        limit = int(requested_limit) if requested_limit else None
    except ValueError:
        limit = None
    allowed = kinds_for_permissions(await rbac.permissions_for(user.id))
    return await search_knowledge(
        query=request.query_params.get("q") or "",
        kind=(request.query_params.get("kind") or "").strip() or None,
        limit=limit,
        allowed_kinds=allowed,
    )


@router.post("/knowledge/reindex")
async def knowledge_reindex(request: Request, _: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    return await rebuild_knowledge(force=True)
