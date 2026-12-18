#!/usr/bin/env python3
"""P5 smoke test: rewrite queue lease, worker protocol, audit receipt, and retry."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

import asyncpg
import httpx

from fixtures import valid_buyin

TASK_ID = "task_p5_fixture"
SEGMENTS = [
    {"id": "p5_s1", "label": "01 开场", "mode": "口播", "speech": "第一句话说清楚。", "visual": "开场画面"},
    {"id": "p5_s2", "label": "02 卖点", "mode": "口播", "speech": "卖点要具体。", "visual": ""},
]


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
        "id": "p5_ref",
        "title": "P5 reference",
        "url": "https://www.douyin.com/video/123456789",
        "source": "douyin",
        "reason": "borrow opening",
        "role": "selling",
    }
    return {
        "id": TASK_ID,
        "productName": "P5 product",
        "productUrl": "https://example.com/product",
        "specification": "",
        "creators": ["P5 creator"],
        "scriptCount": 1,
        "brief": "",
        "stage": "creator",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 1, "buyin": valid_buyin("https://example.com/product", "p5_product")},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [candidate],
        "benchmarksApproved": True,
        "approvedBenchmarkIds": ["p5_ref"],
        "approvedBy": "owner",
        "approvedAt": now,
        "benchmarkJudgments": [
            {
                "benchmarkId": "p5_ref",
                "verdict": "accepted",
                "reason": "adopt",
                "use": True,
                "id": "p5_j1",
                "actor": "owner",
                "at": now,
                "taskRevision": 1,
                "candidate": candidate,
                "productName": "P5 product",
                "creators": ["P5 creator"],
            }
        ],
        "importedBenchmarks": {"source": "feishu", "importedAt": now, "candidates": [candidate], "sourceRecordIds": []},
        "creatorAnalysis": [{"creator": "P5 creator", "summary": "fit", "videoUrls": ["https://www.douyin.com/video/987654321"]}],
        "creatorAnalysisComplete": True,
        "scriptIds": [],
        "events": [],
        "createdBy": "owner",
        "createdAt": now,
        "updatedAt": now,
    }


def draft_payload(script_id: str) -> dict:
    return {
        "taskId": TASK_ID,
        "scriptId": script_id,
        "title": "P5 draft",
        "creator": "P5 creator",
        "product": "P5 product",
        "segments": [dict(segment) for segment in SEGMENTS],
        "references": [{"name": "对标", "url": "https://www.douyin.com/video/123456789", "scope": "开场借鉴"}],
        "facts": ["面料为真丝"],
    }


def audit_receipt(script_id: str, version: int, feedback_ids: list[str], segments: list[dict]) -> dict:
    payload = {
        "scriptId": script_id,
        "expectedVersion": version,
        "feedbackIds": sorted(feedback_ids),
        "segments": [
            {field: segment[field] for field in ("id", "label", "mode", "speech", "visual")}
            for segment in segments
        ],
    }
    output = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "provider": "codex",
        "model": "gpt-5",
        "verdict": "pass",
        "summary": "审核通过，只改反馈句。",
        "reviewedAt": "2026-11-26T00:00:00Z",
        "calls": 1,
        "inputHash": "0" * 64,
        "outputHash": output,
        "usage": None,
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
        for key in (
            f"script-task:{script_id}",
            f"sentence_locks:{script_id}",
            f"sentence_mode:{script_id}",
            f"rewrite_failure:{script_id}",
        ):
            await conn.execute("DELETE FROM app_meta WHERE key = $1", key)
        await conn.execute("DELETE FROM app_meta WHERE key LIKE $1", f"script_audit:{script_id}:%")
        await conn.execute("DELETE FROM app_meta WHERE key LIKE $1", f"pending_audit:{script_id}:%")
        await conn.execute("DELETE FROM app_meta WHERE key LIKE $1", f"employee_retry:{script_id}:%")
        await conn.execute("DELETE FROM app_meta WHERE key LIKE $1", f"rewrite_resumed:{script_id}:%")
        await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", TASK_ID)
    await conn.close()


def mcp(client: httpx.Client, token: str, name: str, arguments: dict) -> tuple[bool, dict]:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers={"Authorization": f"Bearer {token}"},
    )
    result = response.json()["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def worker(client: httpx.Client, token: str, payload: dict) -> httpx.Response:
    return client.post(
        "/api/automatic-rewrite",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )


def submit_feedback(client: httpx.Client, script_id: str, origin: dict) -> str:
    response = client.post(
        "/api/feedback",
        json={
            "scriptId": script_id,
            "segmentId": "p5_s1",
            "baseVersion": 1,
            "proposedText": "第一句话更具体。",
            "proposedVisual": "",
            "reason": "开场太泛",
            "tags": ["AI腔"],
            "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
        },
        headers=origin,
    )
    check(response.status_code == 201, f"feedback {response.status_code}")
    return response.json()["feedback"]["id"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")
    worker_token = os.environ.get("REWRITE_WORKER_TOKEN", "")
    mcp_token = os.environ.get("MCP_TOKEN", "")
    check(bool(worker_token) and bool(mcp_token), "worker or MCP token missing")
    origin = {"Origin": args.base}
    run = secrets.token_hex(3)
    first_id = f"p5_{run}_a"
    second_id = f"p5_{run}_b"
    script_ids = [first_id, second_id]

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
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            check(worker(admin, "wrong-token", {"action": "claim", "waitSeconds": 0}).status_code == 401, "worker auth")

            error, created = mcp(admin, mcp_token, "create_script_draft", draft_payload(first_id))
            check(not error, f"create first draft {created}")
            feedback_id = submit_feedback(admin, first_id, origin)

            response = worker(admin, worker_token, {"action": "claim", "waitSeconds": 0})
            check(response.status_code == 200, f"claim {response.status_code}")
            item = response.json()
            check(item["job"]["scriptId"] == first_id, "claim picks queued script")
            lease = item["job"]["leaseToken"]
            check(item["feedbackIds"] == [feedback_id], "claim returns pending feedback")
            check(item["bundle"]["script"]["version"] == 1, "claim bundle version")

            response = worker(admin, worker_token, {"action": "progress", "scriptId": first_id, "leaseToken": lease, "phase": "local_generation"})
            check(response.status_code == 200, "progress")
            response = worker(admin, worker_token, {"action": "heartbeat", "scriptId": first_id, "leaseToken": lease})
            check(response.status_code == 200, "heartbeat")

            segments = [
                dict(item["bundle"]["script"]["segments"][0], speech="第一句话更具体。"),
                dict(item["bundle"]["script"]["segments"][1]),
            ]
            revision = {
                "scriptId": first_id,
                "expectedVersion": 1,
                "segments": segments,
                "changeSummary": "按反馈只改开场句。",
                "feedbackIds": [feedback_id],
            }
            receipt = audit_receipt(first_id, 1, [feedback_id], segments)
            response = worker(admin, worker_token, {"action": "complete", "scriptId": first_id, "leaseToken": lease, "revision": revision, "audit": receipt})
            check(response.status_code == 200, f"complete {response.status_code} {response.text[:200]}")
            completed = response.json()
            check(completed["script"]["version"] == 2 and completed["script"]["status"] == "revision_ready", "complete version")
            check(completed["script"]["aiCheck"]["audit"]["outputHash"] == receipt["outputHash"], "audit stored")
            check(completed["resolvedFeedbackIds"] == [feedback_id], "feedback resolved")

            response = worker(admin, worker_token, {"action": "complete", "scriptId": first_id, "leaseToken": lease, "revision": revision, "audit": receipt})
            check(response.status_code == 200 and response.json().get("idempotent") is True, "complete idempotent")

            workbench = admin.get("/api/workbench").json()["automaticRewrite"]
            check(workbench["enabled"] and workbench["online"], "worker online after claim")

            error, created = mcp(admin, mcp_token, "create_script_draft", draft_payload(second_id))
            check(not error, f"create second draft {created}")
            second_feedback = submit_feedback(admin, second_id, origin)
            response = worker(admin, worker_token, {"action": "claim", "waitSeconds": 0})
            check(response.status_code == 200 and response.json()["job"]["scriptId"] == second_id, "claim second")
            lease = response.json()["job"]["leaseToken"]
            response = worker(
                admin,
                worker_token,
                {"action": "fail", "scriptId": second_id, "leaseToken": lease, "reason": "save_failed", "detail": "写回核对失败"},
            )
            check(response.status_code == 200 and response.json()["retry"] is False, "fail stops")

            workbench = admin.get("/api/workbench").json()["automaticRewrite"]
            job = next(entry for entry in workbench["jobs"] if entry["scriptId"] == second_id)
            check(job["status"] == "failed" and job["canRetry"] and job["retryHint"], "failed job is retryable")

            response = admin.post(f"/api/scripts/{second_id}/retry", json={"expectedVersion": 1}, headers=origin)
            check(response.status_code == 200 and response.json()["queued"], f"retry {response.status_code}")
            response = admin.post(f"/api/scripts/{second_id}/retry", json={"expectedVersion": 1}, headers=origin)
            check(response.status_code == 409, f"second retry should 409, got {response.status_code}")

            response = worker(admin, worker_token, {"action": "claim", "waitSeconds": 0})
            check(response.status_code == 200 and response.json()["job"]["scriptId"] == second_id, "claim retried job")
            lease = response.json()["job"]["leaseToken"]
            response = worker(
                admin,
                worker_token,
                {"action": "fail", "scriptId": second_id, "leaseToken": lease, "reason": "save_failed"},
            )
            check(response.status_code == 200, "fail again")
            workbench = admin.get("/api/workbench").json()["automaticRewrite"]
            job = next(entry for entry in workbench["jobs"] if entry["scriptId"] == second_id)
            check(not job["canRetry"], "manual retry key is one-shot")

            response = worker(
                admin,
                worker_token,
                {"action": "resume", "scriptId": second_id, "expectedVersion": 1, "feedbackIds": [second_feedback], "reason": "补写审核回执后继续"},
            )
            check(response.status_code == 200 and response.json()["queued"], f"resume {response.status_code}")
    finally:
        asyncio.run(db_cleanup(dsn, script_ids))

    print("p5 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
