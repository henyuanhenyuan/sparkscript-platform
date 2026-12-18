from pathlib import Path

from casbin import AsyncEnforcer
from casbin_async_sqlalchemy_adapter import Adapter
from sqlalchemy import text

from app.core.db import engine, session_factory

MODEL_PATH = Path(__file__).resolve().parent / "rbac_model.conf"

_enforcer: AsyncEnforcer | None = None


async def init_rbac() -> AsyncEnforcer:
    global _enforcer
    _enforcer = AsyncEnforcer(str(MODEL_PATH), Adapter(engine))
    await _enforcer.load_policy()
    return _enforcer


def enforcer() -> AsyncEnforcer:
    if _enforcer is None:
        raise RuntimeError("RBAC is not initialized")
    return _enforcer


async def reload() -> None:
    await enforcer().load_policy()


async def roles_for(user_id: str, session=None) -> list[str]:
    if session is None:
        async with session_factory() as local:
            return await roles_for(user_id, local)
    role = (await session.execute(text("SELECT role FROM users WHERE id=:id AND is_active"), {"id":user_id})).scalar_one_or_none()
    return [role] if role else []


async def allowed(user_id: str, permission: str) -> bool:
    roles = await roles_for(user_id)
    return bool(roles and permits(roles[0], permission))


def permits(role: str, permission: str) -> bool:
    from app.core.seed import BUILTIN_ROLES
    template = BUILTIN_ROLES.get(role)
    return bool(template and ("*" in template[1] or permission in template[1])
                and enforcer().enforce(role, permission, "access"))


async def permissions_for(user_id: str, session=None) -> list[str]:
    roles = await roles_for(user_id, session)
    return permissions_for_role(roles[0]) if roles else []


def permissions_for_role(role: str) -> list[str]:
    from app.core.seed import PERMISSIONS
    return sorted(code for code, _, _ in PERMISSIONS if permits(role, code))


def role_permissions(role: str) -> list[str]:
    return sorted(rule[1] for rule in enforcer().get_filtered_policy(0, role))
