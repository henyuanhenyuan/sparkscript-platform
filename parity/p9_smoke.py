#!/usr/bin/env python3
"""P9 smoke test: metrics snapshot, RBAC, and SSE updates."""

import argparse
import asyncio
import json
import os
import secrets
import sys
import time
from pathlib import Path

import asyncpg
import httpx

TABLES = ("scripts", "feedback", "hooks", "rules")


def load_env(path: str) -> None:
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")


def dsn() -> str:
    return os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")


async def db_counts() -> dict[str, int]:
    conn = await asyncpg.connect(dsn())
    try:
        return {table: await conn.fetchval(f'SELECT count(*) FROM "{table}"') for table in TABLES}
    finally:
        await conn.close()


async def db_insert_rule(rule_id: str) -> None:
    conn = await asyncpg.connect(dsn())
    try:
        await conn.execute(
            "INSERT INTO rules (id, title, detail, example) VALUES ($1, $2, $3, NULL)",
            rule_id,
            "P9 实时推送探针",
            "插入后应触发 SSE 指标事件，测试结束删除。",
        )
    finally:
        await conn.close()


async def db_delete_rule(rule_id: str) -> None:
    conn = await asyncpg.connect(dsn())
    try:
        await conn.execute("DELETE FROM rules WHERE id = $1", rule_id)
    finally:
        await conn.close()


async def db_cleanup_user(user_id: str | None) -> None:
    if not user_id:
        return
    conn = await asyncpg.connect(dsn())
    try:
        await conn.execute("DELETE FROM sessions WHERE user_id = $1", user_id)
        await conn.execute("DELETE FROM casbin_rule WHERE v0 = $1", f"user:{user_id}")
        await conn.execute("DELETE FROM auth_events WHERE user_id = $1", user_id)
        await conn.execute("DELETE FROM users WHERE id = $1", user_id)
    finally:
        await conn.close()


async def read_event(lines) -> tuple[str, object]:
    event = ""
    async for line in lines:
        if line.startswith("event: "):
            event = line[7:].strip()
        elif line.startswith("data: ") and event:
            return event, json.loads(line[6:])
    raise SystemExit("FAIL: SSE stream ended before an event arrived")


async def sse_case(base: str, origin: dict[str, str], email: str, password: str) -> None:
    rule_id = f"p9_rule_{secrets.token_hex(4)}"
    async with httpx.AsyncClient(base_url=base, timeout=40) as client:
        login = await client.post("/api/session", json={"email": email, "password": password}, headers=origin)
        check(login.status_code == 200, "SSE login")
        try:
            async with client.stream("GET", "/api/events") as response:
                check(response.status_code == 200, f"SSE status {response.status_code}")
                check(
                    response.headers.get("content-type", "").startswith("text/event-stream"),
                    "SSE content type",
                )
                lines = response.aiter_lines()
                event, snapshot = await asyncio.wait_for(read_event(lines), timeout=15)
                check(event == "snapshot", f"first SSE event is {event}")
                check("scripts" in snapshot and "trend" in snapshot, "SSE snapshot shape")

                await db_insert_rule(rule_id)
                event, update = await asyncio.wait_for(read_event(lines), timeout=20)
                check(event == "metrics", f"change SSE event is {event}")
                check(update["rules"]["total"] == snapshot["rules"]["total"] + 1, "SSE metric change")
        finally:
            await db_delete_rule(rule_id)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    origin = {"Origin": args.base}

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    check(httpx.get(args.base + "/api/metrics").status_code == 401, "metrics needs login")
    check(httpx.get(args.base + "/api/events").status_code == 401, "events need login")

    editor_email = f"p9_editor_{secrets.token_hex(3)}@example.com"
    editor_id = None
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            response = admin.get("/api/metrics")
            check(response.status_code == 200, f"metrics {response.status_code}")
            metrics = response.json()
            for key in ("scripts", "feedback", "reviews", "queue", "tasks", "hooks", "rules", "trend"):
                check(key in metrics, f"metrics missing {key}")
            check(metrics["generatedAt"].endswith("Z"), "metrics timestamp")
            for key, statuses in (
                ("scripts", {"needs_work", "in_review", "revision_ready", "approved", "rejected"}),
                ("feedback", {"draft", "submitted", "resolved"}),
                ("reviews", {"pending", "completed"}),
                ("queue", {"queued", "running", "failed", "idle"}),
                ("hooks", {"pending", "ready", "archived"}),
            ):
                check(statuses <= set(metrics[key]["byStatus"]), f"{key} status keys")
                check(sum(metrics[key]["byStatus"].values()) == metrics[key]["total"], f"{key} totals")
            check(len(metrics["trend"]) == 14, "trend length")
            check(metrics["queue"]["enabled"] == bool(os.environ.get("REWRITE_WORKER_TOKEN")), "queue enabled flag")

            counts = asyncio.run(db_counts())
            check(metrics["scripts"]["total"] == counts["scripts"], "script total")
            check(metrics["feedback"]["total"] == counts["feedback"], "feedback total")
            check(metrics["hooks"]["total"] == counts["hooks"], "hook total")
            check(metrics["rules"]["total"] == counts["rules"], "rule total")

            created = admin.post(
                "/api/users",
                json={"email": editor_email, "name": "P9 Editor", "password": "p9-editor-password", "roles": ["employee"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create editor {created.status_code}")
            editor_id = created.json()["user"]["id"]

        with httpx.Client(base_url=args.base, timeout=30) as editor:
            check(editor.post("/api/session", json={"email": editor_email, "password": "p9-editor-password"}, headers=origin).status_code == 200, "editor login")
            check(editor.get("/api/metrics").status_code == 403, "editor cannot read metrics")

        asyncio.run(sse_case(args.base, origin, args.email, args.password))
    finally:
        asyncio.run(db_cleanup_user(editor_id))

    print("p9 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
