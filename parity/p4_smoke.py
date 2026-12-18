#!/usr/bin/env python3
"""P4 smoke test: approve/reject/export, AI check, revision write-back, and MCP."""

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

from fixtures import valid_buyin

TASK_ID = "task_p4_fixture"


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


def fixture_task() -> dict:
    now = "2026-11-26T00:00:00.000Z"
    candidate = {
        "id": "p4_ref",
        "title": "P4 reference",
        "url": "https://www.douyin.com/video/123456789",
        "source": "douyin",
        "reason": "borrow opening",
        "role": "selling",
    }
    return {
        "id": TASK_ID,
        "productName": "P4 product",
        "productUrl": "https://example.com/product",
        "specification": "",
        "creators": ["P4 creator"],
        "scriptCount": 1,
        "brief": "",
        "stage": "creator",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 1, "buyin": valid_buyin("https://example.com/product", "p4_product")},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [candidate],
        "benchmarksApproved": True,
        "approvedBenchmarkIds": ["p4_ref"],
        "approvedBy": "owner",
        "approvedAt": now,
        "benchmarkJudgments": [
            {
                "benchmarkId": "p4_ref",
                "verdict": "accepted",
                "reason": "adopt",
                "use": True,
                "id": "p4_j1",
                "actor": "owner",
                "at": now,
                "taskRevision": 1,
                "candidate": candidate,
                "productName": "P4 product",
                "creators": ["P4 creator"],
            }
        ],
        "importedBenchmarks": {"source": "feishu", "importedAt": now, "candidates": [candidate], "sourceRecordIds": []},
        "creatorAnalysis": [{"creator": "P4 creator", "summary": "fit", "videoUrls": ["https://www.douyin.com/video/987654321"]}],
        "creatorAnalysisComplete": True,
        "scriptIds": [],
        "events": [],
        "createdBy": "owner",
        "createdAt": now,
        "updatedAt": now,
    }


SEGMENTS = [
    {"id": "p4_s1", "label": "01 开场", "mode": "口播", "speech": "第一句话说清楚。", "visual": "开场画面"},
    {"id": "p4_s2", "label": "02 卖点", "mode": "口播", "speech": "卖点要具体。", "visual": ""},
]


def draft_payload(script_id: str) -> dict:
    return {
        "taskId": TASK_ID,
        "scriptId": script_id,
        "title": "P4 draft",
        "creator": "P4 creator",
        "product": "P4 product",
        "segments": [dict(segment) for segment in SEGMENTS],
        "references": [{"name": "对标", "url": "https://www.douyin.com/video/123456789", "scope": "开场借鉴"}],
        "facts": ["面料为真丝"],
    }


async def db_setup(dsn: str) -> None:
    conn = await asyncpg.connect(dsn)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", TASK_ID)
    await conn.execute(
        "INSERT INTO product_tasks (id, revision, payload, created_at, updated_at) VALUES ($1, 1, $2, $3, $3)",
        TASK_ID,
        json.dumps(fixture_task(), ensure_ascii=False),
        "2026-11-26T00:00:00.000Z",
    )
    await conn.close()


async def db_cleanup(dsn: str, script_ids: list[str]) -> None:
    conn = await asyncpg.connect(dsn)
    for script_id in script_ids:
        await conn.execute("DELETE FROM rewrite_jobs WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM reviews WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM feedback WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_checks WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_confirmations WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_status_events WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_versions WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"script-task:{script_id}")
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"sentence_locks:{script_id}")
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"sentence_mode:{script_id}")
        await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", TASK_ID)
    await conn.close()


def mcp(client: httpx.Client, token: str, method: str, params: dict | None = None) -> dict:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {token}"},
    )
    return response.json()


def tool(client: httpx.Client, token: str, name: str, arguments: dict) -> tuple[bool, dict]:
    body = mcp(client, token, "tools/call", {"name": name, "arguments": arguments})
    result = body["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")
    token = os.environ.get("MCP_TOKEN", "")
    check(bool(token), "MCP_TOKEN missing")
    origin = {"Origin": args.base}
    script_ids: list[str] = []
    run = secrets.token_hex(3)
    first_id = f"p4_script_{run}_a"
    second_id = f"p4_script_{run}_b"

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    asyncio.run(db_setup(dsn))
    try:
        with httpx.Client(base_url=args.base, timeout=20) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")

            check(mcp(admin, token, "initialize")["result"]["protocolVersion"] == "2026-07-28", "initialize")
            tools = mcp(admin, token, "tools/list")["result"]["tools"]
            names = {tool_item["name"] for tool_item in tools}
            check("create_script_draft" in names and "save_script_revision" in names, "tools/list")
            check(admin.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401, "mcp requires token")

            error, created = tool(admin, token, "create_script_draft", draft_payload(first_id))
            check(not error, f"create draft {created}")
            check(created["script"]["version"] == 1 and created["script"]["status"] == "needs_work", "draft shape")
            script_ids.append(first_id)

            error, again = tool(admin, token, "create_script_draft", draft_payload(first_id))
            check(not error and again["script"]["id"] == first_id, "draft idempotent")

            error, checked = tool(
                admin,
                token,
                "record_script_check",
                {"scriptId": first_id, "expectedVersion": 1, "summary": "AI 已核对事实与衔接。"},
            )
            check(not error, f"record check {checked}")
            check(checked["script"]["status"] == "revision_ready", "check moves to revision_ready")
            check(checked["script"]["aiCheck"]["summary"].startswith("AI 已核对"), "check stored")

            export = admin.get(f"/api/export?scriptId={first_id}")
            check(export.status_code == 200, f"export {export.status_code}")
            check("attachment" in export.headers.get("content-disposition", ""), "export disposition")
            bundle = export.json()
            check(bundle["script"]["id"] == first_id and len(bundle["versions"]) == 1, "export bundle")

            approved = admin.post(f"/api/scripts/{first_id}/approve", json={"expectedVersion": 1}, headers=origin)
            check(approved.status_code == 200, f"approve {approved.status_code}")
            approved_script = approved.json()["script"]
            check(approved_script["status"] == "approved", "approved status")
            check(approved_script["confirmation"]["name"] == "负责人", "confirmation name")

            rejected = admin.post(
                f"/api/scripts/{first_id}/rejection",
                json={"action": "reject", "expectedVersion": 1, "expectedUpdatedAt": approved_script["updatedAt"]},
                headers=origin,
            )
            check(rejected.status_code == 200, f"reject {rejected.status_code}")
            rejected_script = rejected.json()["script"]
            check(rejected_script["status"] == "rejected", "rejected status")
            check(rejected_script["rejection"]["previousStatus"] == "approved", "rejection history")

            restored = admin.post(
                f"/api/scripts/{first_id}/rejection",
                json={"action": "restore", "expectedVersion": 1, "expectedUpdatedAt": rejected_script["updatedAt"]},
                headers=origin,
            )
            check(restored.status_code == 200, f"restore {restored.status_code}")
            check(restored.json()["script"]["status"] == "approved", "restore previous status")

            error, created = tool(admin, token, "create_script_draft", draft_payload(second_id))
            check(not error, f"create second draft {created}")
            script_ids.append(second_id)

            feedback = admin.post(
                "/api/feedback",
                json={
                    "scriptId": second_id,
                    "segmentId": "p4_s1",
                    "baseVersion": 1,
                    "proposedText": "第一句话更具体。",
                    "proposedVisual": "",
                    "reason": "开场太泛",
                    "tags": ["AI腔"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            check(feedback.status_code == 201, f"feedback {feedback.status_code}")
            feedback_id = feedback.json()["feedback"]["id"]

            locked = admin.post(
                f"/api/scripts/{second_id}/sentences",
                json={"action": "lock", "segmentId": "p4_s2", "expectedVersion": 1, "locked": True},
                headers=origin,
            )
            check(locked.status_code == 200, f"lock {locked.status_code}")

            error, queue = tool(admin, token, "list_review_queue", {})
            check(not error and any(item["id"] == feedback_id for item in queue["feedback"]), "review queue")
            error, review = tool(admin, token, "get_script_review", {"scriptId": second_id})
            check(not error and review["script"]["sentenceLocks"][0]["segmentId"] == "p4_s2", "get script review")

            changed = [dict(SEGMENTS[0], speech="第一句话更具体。"), dict(SEGMENTS[1], speech="卖点被改动。")]
            error, blocked = tool(
                admin,
                token,
                "save_script_revision",
                {
                    "scriptId": second_id,
                    "expectedVersion": 1,
                    "segments": changed,
                    "changeSummary": "只改开头",
                    "feedbackIds": [feedback_id],
                },
            )
            check(error and "锁定" in blocked["error"], f"locked sentence blocked: {blocked}")

            revision = admin.post(
                f"/api/scripts/{second_id}/sentences",
                json={"action": "lock", "segmentId": "p4_s2", "expectedVersion": 1, "locked": False},
                headers=origin,
            )
            check(revision.status_code == 200, f"unlock {revision.status_code}")

            error, blocked = tool(
                admin,
                token,
                "save_script_revision",
                {
                    "scriptId": second_id,
                    "expectedVersion": 1,
                    "segments": [dict(SEGMENTS[0], speech="第一句话更具体。"), dict(SEGMENTS[1])],
                    "changeSummary": "只改开头",
                    "feedbackIds": [feedback_id],
                },
            )
            check(not error, f"revision {blocked}")
            check(blocked["script"]["version"] == 2 and blocked["script"]["status"] == "revision_ready", "revision version")
            check(blocked["resolvedFeedbackIds"] == [feedback_id], "feedback resolved")

            detail = admin.get(f"/api/scripts/{second_id}").json()
            check(detail["feedback"][0]["status"] == "resolved", "feedback status resolved")
            check(detail["feedback"][0]["resolution"] == "只改开头", "feedback resolution")

            error, checked = tool(
                admin,
                token,
                "record_script_check",
                {"scriptId": second_id, "expectedVersion": 2, "summary": "改稿后复核通过。"},
            )
            check(not error, f"second check {checked}")
            approved = admin.post(f"/api/scripts/{second_id}/approve", json={"expectedVersion": 2}, headers=origin)
            check(approved.status_code == 200 and approved.json()["script"]["status"] == "approved", "approve revision")

            error, tasks = tool(admin, token, "list_product_tasks", {})
            check(not error and any(task["id"] == TASK_ID for task in tasks["tasks"]), "list product tasks")
            error, task = tool(admin, token, "get_product_task", {"taskId": TASK_ID})
            check(not error and task["task"]["id"] == TASK_ID, "get product task")
    finally:
        asyncio.run(db_cleanup(dsn, script_ids))

    print("p4 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
