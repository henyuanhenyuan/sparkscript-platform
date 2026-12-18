#!/usr/bin/env python3
"""P9 memory smoke: CRUD, RBAC, worker delivery, and the MCP tool."""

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

import p9_worker_smoke as base


def dsn() -> str:
    return os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")


async def cleanup_memories(memory_ids: list[str], user_id: str | None, task_id: str, script_ids: list[str]) -> None:
    await base.db_cleanup(task_id, script_ids)
    conn = await asyncpg.connect(dsn())
    try:
        for memory_id in memory_ids:
            await conn.execute("DELETE FROM memories WHERE id = $1", memory_id)
        if user_id:
            await conn.execute("DELETE FROM sessions WHERE user_id = $1", user_id)
            await conn.execute("DELETE FROM casbin_rule WHERE v0 = $1", f"user:{user_id}")
            await conn.execute("DELETE FROM auth_events WHERE user_id = $1", user_id)
            await conn.execute("DELETE FROM users WHERE id = $1", user_id)
    finally:
        await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    base.load_env(args.env)
    origin = {"Origin": args.base}
    worker_token = os.environ.get("REWRITE_WORKER_TOKEN", "").strip()
    mcp_token = os.environ.get("MCP_TOKEN", "").strip()
    base.check(bool(worker_token), "REWRITE_WORKER_TOKEN missing")

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    base.check(httpx.get(args.base + "/api/memories").status_code == 401, "memories need login")

    run = secrets.token_hex(3)
    task_id = f"task_p9mem_{run}"
    script_id = f"p9mem_{run}"
    memory_ids: list[str] = []
    viewer_id = None
    viewer_email = f"p9mem_viewer_{run}@example.com"
    title = f"P9 记忆 {run}"
    asyncio.run(base.db_setup(task_id))
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            base.check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            created = admin.post("/api/memories", json={"scope": "global", "scopeValue": "", "title": title, "content": "开头不要使用“姐妹们”。"}, headers=origin)
            base.check(created.status_code == 201, f"create memory {created.status_code} {created.text[:200]}")
            global_memory = created.json()["memory"]
            memory_ids.append(global_memory["id"])
            duplicate = admin.post("/api/memories", json={"scope": "global", "scopeValue": "", "title": title, "content": "重复"}, headers=origin)
            base.check(duplicate.status_code == 409, f"duplicate memory {duplicate.status_code}")

            scoped = admin.post(
                "/api/memories",
                json={"scope": "product", "scopeValue": "P9 记忆产品", "title": f"产品记忆 {run}", "content": "不得宣称医疗功效。"},
                headers=origin,
            )
            base.check(scoped.status_code == 201, f"scoped memory {scoped.status_code}")
            memory_ids.append(scoped.json()["memory"]["id"])

            listed = admin.get("/api/memories")
            base.check(listed.status_code == 200 and len(listed.json()["memories"]) >= 2, "list memories")
            base.check(listed.json()["counts"]["global"] >= 1 and listed.json()["counts"]["product"] >= 1, "memory counts")

            updated = admin.patch(
                f"/api/memories/{global_memory['id']}",
                json={"title": title, "content": "开头不要使用“姐妹们”，称呼具体人群。", "status": "active", "expectedRevision": 1},
                headers=origin,
            )
            base.check(updated.status_code == 200 and updated.json()["memory"]["revision"] == 2, "update memory")
            stale = admin.patch(
                f"/api/memories/{global_memory['id']}",
                json={"title": title, "content": "旧版本", "status": "active", "expectedRevision": 1},
                headers=origin,
            )
            base.check(stale.status_code == 409, f"stale revision {stale.status_code}")

            viewer = admin.post(
                "/api/users",
                json={"email": viewer_email, "name": "P9 Mem Viewer", "password": "p9-mem-viewer-pass", "roles": ["employee"]},
                headers=origin,
            )
            base.check(viewer.status_code in (200, 201), "create viewer")
            viewer_id = viewer.json()["user"]["id"]

        with httpx.Client(base_url=args.base, timeout=30) as viewer_client:
            base.check(viewer_client.post("/api/session", json={"email": viewer_email, "password": "p9-mem-viewer-pass"}, headers=origin).status_code == 200, "viewer login")
            base.check(viewer_client.get("/api/memories").status_code == 403, "employee cannot read raw memories")
            base.check(
                viewer_client.post("/api/memories", json={"scope": "global", "scopeValue": "", "title": f"viewer {run}", "content": "x"}, headers=origin).status_code == 403,
                "viewer cannot write",
            )

        with httpx.Client(base_url=args.base, timeout=30) as admin:
            admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin)
            error, created = base.mcp(admin, mcp_token, "create_script_draft", base.draft_payload(task_id, script_id))
            base.check(not error, f"create draft {created}")
            # Match the product/creator of the fixture so the scoped memory applies.
            product_memory = admin.post(
                "/api/memories",
                json={"scope": "product", "scopeValue": "P9 worker product", "title": f"改稿产品记忆 {run}", "content": "结尾不要制造限时库存。"},
                headers=origin,
            )
            base.check(product_memory.status_code == 201, "fixture product memory")
            memory_ids.append(product_memory.json()["memory"]["id"])
            feedback = admin.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "w_s1",
                    "baseVersion": 1,
                    "proposedText": base.PROPOSED,
                    "proposedVisual": "",
                    "reason": "开场太泛",
                    "tags": ["开场"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            base.check(feedback.status_code == 201, "feedback")

        with httpx.Client(base_url=args.base, timeout=40) as worker:
            claim = worker.post(
                "/api/automatic-rewrite",
                json={"action": "claim", "waitSeconds": 10},
                headers={"Authorization": f"Bearer {worker_token}"},
            )
            base.check(claim.status_code == 200 and claim.json().get("job"), "claim job")
            item = claim.json()
            base.check(item["job"]["scriptId"] == script_id, "claimed our script")
            delivered = {memory["title"] for memory in item.get("memories") or []}
            base.check(title in delivered, f"global memory not delivered: {delivered}")
            base.check(f"改稿产品记忆 {run}" in delivered, f"product memory not delivered: {delivered}")
            worker.post(
                "/api/automatic-rewrite",
                json={
                    "action": "fail",
                    "scriptId": script_id,
                    "leaseToken": item["job"]["leaseToken"],
                    "reason": "generation_failed",
                    "detail": "memory smoke",
                },
                headers={"Authorization": f"Bearer {worker_token}"},
            )

        if mcp_token:
            listed = httpx.post(
                args.base + "/mcp",
                headers={"Authorization": f"Bearer {mcp_token}", "content-type": "application/json"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_memories", "arguments": {}}},
                timeout=30,
            ).json()
            payload = json.loads(listed["result"]["content"][0]["text"])
            base.check(any(memory["title"] == title for memory in payload["memories"]), "MCP memories")
    finally:
        asyncio.run(cleanup_memories(memory_ids, viewer_id, task_id, [script_id]))

    print("p9 memory smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
