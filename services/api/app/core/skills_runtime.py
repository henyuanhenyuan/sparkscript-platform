"""Enabled writing skills, injected into every AI prompt."""

import json
from contextlib import asynccontextmanager

from sqlalchemy import text

from app.core.db import session_factory

STORE_KEY = "skills"


def _decode(raw: str | None) -> list[dict]:
    try:
        data = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


async def read_skills() -> list[dict]:
    async with session_factory() as session:
        raw = await session.scalar(text("SELECT value FROM app_meta WHERE key = :key"), {"key": STORE_KEY})
    return _decode(raw)


@asynccontextmanager
async def edit_skills():
    async with session_factory.begin() as session:
        await session.execute(
            text("INSERT INTO app_meta (key, value) VALUES (:key, '[]') ON CONFLICT DO NOTHING"),
            {"key": STORE_KEY},
        )
        raw = await session.scalar(text("SELECT value FROM app_meta WHERE key = :key FOR UPDATE"), {"key": STORE_KEY})
        skills = _decode(raw)
        yield skills
        await session.execute(
            text("UPDATE app_meta SET value = :value WHERE key = :key"),
            {"key": STORE_KEY, "value": json.dumps(skills, ensure_ascii=False)},
        )


async def enabled_skills(limit: int = 8) -> list[dict]:
    try:
        data = await read_skills()
    except Exception:  # noqa: BLE001 - skills are optional prompt material
        return []
    skills = [
        item
        for item in data
        if item.get("enabled") and str(item.get("prompt") or "").strip()
    ]
    return skills[: max(1, min(20, limit))]


async def skills_prompt(limit: int = 8) -> str:
    skills = await enabled_skills(limit)
    if not skills:
        return ""
    lines = ["团队启用的写作 Skill（必须遵守）："]
    for skill in skills:
        name = str(skill.get("name") or "技能").strip()
        description = str(skill.get("description") or "").strip()
        prompt = str(skill.get("prompt") or "").strip()
        lines.append(f"- {name}{('：' + description) if description else ''}")
        lines.append(f"  {prompt[:2000]}")
    return "\n".join(lines)
