from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.core import auth, rbac
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.seed import PERMISSIONS

router = APIRouter(tags=["roles"])
require_read = auth.require_permission("role.read")


@router.get("/roles")
async def list_roles(_: CurrentUser = Depends(require_read)) -> dict:
    async with session_factory() as session:
        rows = (await session.execute(text("""
            SELECT r.name,r.description,r.created_at,count(u.id) AS count
            FROM roles r LEFT JOIN users u ON u.role=r.name
            GROUP BY r.name,r.description,r.created_at ORDER BY
            CASE r.name WHEN 'boss' THEN 1 WHEN 'root' THEN 2 ELSE 3 END
        """))).mappings()
        return {"roles":[{"name":row["name"],"description":row["description"],"builtin":True,
                          "createdAt":row["created_at"],"permissions":rbac.role_permissions(row["name"]),
                          "userCount":row["count"]} for row in rows]}


@router.get("/permissions")
async def list_permissions(_: CurrentUser = Depends(require_read)) -> dict:
    return {"permissions":[{"code":code, "description":description, "group":group}
                           for code,description,group in PERMISSIONS]}
