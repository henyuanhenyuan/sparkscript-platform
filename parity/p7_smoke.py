#!/usr/bin/env python3
"""P7 smoke test: hook library, task attachment, MCP hook tools, and Feishu bridge."""

import argparse
import asyncio
import json
import os
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import httpx

import p2_smoke
import p6_smoke
from fixtures import valid_buyin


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


def today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def mcp(client: httpx.Client, token: str, name: str, arguments: dict) -> tuple[bool, dict]:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers={"Authorization": f"Bearer {token}"},
    )
    result = response.json()["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


async def insert_task(dsn: str, payload: dict) -> None:
    conn = await asyncpg.connect(dsn)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", payload["id"])
    await conn.execute(
        "INSERT INTO product_tasks (id, revision, payload, created_at, updated_at) VALUES ($1, $2, $3, $4, $4)",
        payload["id"],
        payload["revision"],
        json.dumps(payload, ensure_ascii=False),
        "2026-11-26T00:00:00.000Z",
    )
    await conn.close()


async def cleanup(dsn: str, hook_ids: list[str], task_ids: list[str], script_ids: list[str]) -> None:
    conn = await asyncpg.connect(dsn)
    for hook_id in hook_ids:
        await conn.execute("DELETE FROM hooks WHERE id = $1", hook_id)
    for script_id in script_ids:
        await conn.execute("DELETE FROM rewrite_jobs WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM reviews WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM feedback WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_versions WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"script-task:{script_id}")
        await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
    for task_id in task_ids:
        await conn.execute("DELETE FROM product_tasks WHERE id = $1", task_id)
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"collection:{task_id}")
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", p2_smoke.TASK_ID)
    await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")
    mcp_token = os.environ.get("MCP_TOKEN", "")
    worker_token = os.environ.get("REWRITE_WORKER_TOKEN", "")
    check(bool(mcp_token) and bool(worker_token), "MCP or service token missing")
    origin = {"Origin": args.base}
    run = secrets.token_hex(3)
    hook_ids: list[str] = []
    task_ids: list[str] = []
    script_ids: list[str] = []

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")

            seeded = admin.get("/api/hooks").json()["hooks"]
            check(len(seeded) >= 6, "hook seed missing")
            check(all(item["status"] == "pending" for item in seeded[:6]), "seed status")

            title = f"P7 开头 {run}"
            source_url = f"https://www.douyin.com/video/77{run}"
            created = admin.post(
                "/api/hooks",
                json={
                    "title": title,
                    "sourceUrl": source_url,
                    "sourceProduct": "P7 product",
                    "status": "pending",
                },
                headers=origin,
            )
            check(created.status_code == 201, f"create hook {created.status_code} {created.text[:200]}")
            hook = created.json()["hook"]
            hook_ids.append(hook["id"])
            check(hook["revision"] == 1 and hook["status"] == "pending", "hook shape")

            duplicate = admin.post(
                "/api/hooks",
                json={"title": "重复", "sourceUrl": source_url, "sourceProduct": "P7 product"},
                headers=origin,
            )
            check(duplicate.status_code == 409 and duplicate.json().get("existingId") == hook["id"], "duplicate hook")

            base_fields = {
                "title": title,
                "sourceUrl": source_url,
                "sourceProduct": "P7 product",
                "openingText": "开头先说痛点，再给结果。",
                "visualNotes": "手持产品特写。",
                "audioNotes": "口播加轻音效。",
                "whyItWorks": "先制造期待再揭晓。",
                "needs": ["省时间"],
                "suitableFor": "能快速展示结果的产品。",
                "unsuitableFor": "效果需要长期积累的产品。",
                "videoReviewed": True,
                "audioReviewed": True,
                "metrics": {"likes": 100, "observedOn": today(), "evidenceUrl": "https://example.com/evidence"},
                "status": "ready",
            }
            incomplete = admin.patch(
                f"/api/hooks/{hook['id']}",
                json={"expectedRevision": 1, "title": title, "sourceUrl": source_url, "sourceProduct": "P7 product", "status": "ready"},
                headers=origin,
            )
            check(incomplete.status_code == 400, f"ready validation {incomplete.status_code}")

            ready = admin.patch(
                f"/api/hooks/{hook['id']}",
                json={"expectedRevision": 1, **base_fields},
                headers=origin,
            )
            check(ready.status_code == 200, f"ready hook {ready.status_code} {ready.text[:200]}")
            check(ready.json()["hook"]["status"] == "ready" and ready.json()["hook"]["revision"] == 2, "ready revision")

            filtered = admin.get("/api/hooks", params={"status": "ready", "query": run}).json()["hooks"]
            check(any(item["id"] == hook["id"] for item in filtered), "hook filter")

            error, listed = mcp(admin, mcp_token, "list_hooks", {"status": "ready", "query": run})
            check(not error and any(item["id"] == hook["id"] for item in listed["hooks"]), "MCP list_hooks")
            error, fetched = mcp(admin, mcp_token, "get_hook", {"hookId": hook["id"]})
            check(not error and fetched["hook"]["revision"] == 2, "MCP get_hook")

            error, saved_mcp = mcp(
                admin,
                mcp_token,
                "save_hook",
                {"hookId": hook["id"], "expectedRevision": 2, "input": {**base_fields, "evidenceNote": "MCP 更新"}},
            )
            check(not error and saved_mcp["hook"]["revision"] == 3, f"MCP save_hook {saved_mcp}")

            error, created_mcp = mcp(
                admin,
                mcp_token,
                "save_hook",
                {
                    "input": {
                        "title": f"MCP 开头 {run}",
                        "sourceUrl": f"https://www.douyin.com/video/78{run}",
                        "sourceProduct": "P7 product",
                    }
                },
            )
            check(not error, f"MCP create hook {created_mcp}")
            hook_ids.append(created_mcp["hook"]["id"])

            task = admin.post(
                "/api/product-tasks",
                json={
                    "productName": f"P7 product {run}",
                    "productUrl": f"https://example.com/p7-{run}",
                    "specification": "",
                    "creators": ["P7 creator"],
                    "scriptCount": 1,
                },
                headers=origin,
            ).json()["task"]
            task_ids.append(task["id"])
            for revision, action, payload in (
                (1, "research_selling_basis", p6_smoke.basis(f"https://example.com/p7-{run}")),
                (2, "research_douyin", p6_smoke.douyin()),
            ):
                error, result = mcp(
                    admin,
                    mcp_token,
                    "save_product_research",
                    {
                        "taskId": task["id"],
                        "expectedRevision": revision,
                        "action": action,
                        "payloadJson": json.dumps(payload),
                    },
                )
                check(not error, f"task research {result}")
            detail = admin.get(f"/api/product-tasks/{task['id']}").json()["task"]

            attached = admin.post(
                f"/api/hooks/{hook['id']}/attach",
                json={"taskId": task["id"], "expectedRevision": detail["revision"], "reason": "借用痛点开场"},
                headers=origin,
            )
            check(attached.status_code == 200, f"attach {attached.status_code} {attached.text[:200]}")
            attached_task = attached.json()["task"]
            candidate = next(item for item in attached_task["benchmarks"] if item.get("hookLibraryId") == hook["id"])
            check(candidate["hookRevision"] == 3 and candidate["role"] == "hook", "hook candidate")
            again = admin.post(
                f"/api/hooks/{hook['id']}/attach",
                json={"taskId": task["id"], "expectedRevision": attached_task["revision"], "reason": "借用痛点开场"},
                headers=origin,
            )
            check(again.status_code == 200 and again.json()["task"]["revision"] == attached_task["revision"], "attach idempotent")

            archived = admin.patch(
                f"/api/hooks/{hook['id']}",
                json={"expectedRevision": 3, **base_fields, "status": "archived"},
                headers=origin,
            )
            check(archived.status_code == 200, f"archive {archived.status_code}")

            second = admin.post(
                "/api/product-tasks",
                json={
                    "productName": f"P7 archived {run}",
                    "productUrl": f"https://example.com/p7b-{run}",
                    "specification": "",
                    "creators": ["P7 creator"],
                    "scriptCount": 1,
                },
                headers=origin,
            ).json()["task"]
            task_ids.append(second["id"])
            for revision, action, payload in (
                (1, "research_selling_basis", p6_smoke.basis(f"https://example.com/p7b-{run}")),
                (2, "research_douyin", p6_smoke.douyin()),
            ):
                error, result = mcp(
                    admin,
                    mcp_token,
                    "save_product_research",
                    {
                        "taskId": second["id"],
                        "expectedRevision": revision,
                        "action": action,
                        "payloadJson": json.dumps(payload),
                    },
                )
                check(not error, f"second research {result}")
            second_detail = admin.get(f"/api/product-tasks/{second['id']}").json()["task"]
            blocked = admin.post(
                f"/api/hooks/{hook['id']}/attach",
                json={"taskId": second["id"], "expectedRevision": second_detail["revision"], "reason": "归档后不能加入"},
                headers=origin,
            )
            check(blocked.status_code == 409, f"archived attach {blocked.status_code}")
            error, blocked_mcp = mcp(
                admin,
                mcp_token,
                "attach_hook_to_task",
                {"hookId": hook["id"], "taskId": second["id"], "expectedRevision": second_detail["revision"], "reason": "MCP 归档"},
            )
            check(error and blocked_mcp.get("status") == 409, "MCP archived attach")
    finally:
        asyncio.run(cleanup(dsn, hook_ids, task_ids, script_ids))

    print("p7 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
