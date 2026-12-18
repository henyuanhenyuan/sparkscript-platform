from fastapi import APIRouter, Depends

from app.core import auth
from app.core.auth import CurrentUser
from app.core.pipeline import awaiting_queue
from app.core.scripts.repo import get_workbench

router = APIRouter(tags=["workbench"])
require_read = auth.require_permission("script.read")


@router.get("/workbench")
async def workbench(user: CurrentUser = Depends(require_read)) -> dict:
    data = await get_workbench(user)
    data["pipeline"] = await awaiting_queue()
    return data