from fastapi import APIRouter, Depends, Request, Response

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.scripts.actions import export_bundle
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["export"])
require_export = auth.require_permission("export.run")


@router.get("/export")
async def export_script(
    request: Request,
    response: Response,
    user: CurrentUser = Depends(require_export),
) -> dict:
    script_id = (request.query_params.get("scriptId") or "").strip()
    if not script_id:
        raise ApiError(400, "请选择需要导出的脚本。")
    validate_id(script_id)
    bundle = await export_bundle(user, script_id)
    response.headers["Content-Disposition"] = f'attachment; filename="script-{script_id}.json"'
    return bundle