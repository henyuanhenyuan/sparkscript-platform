#!/usr/bin/env python3
"""P2 smoke test: workbench reads, script detail, create gate, and RBAC."""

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

TASK_ID = "task_p2_fixture"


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
        "id": "p2_ref",
        "title": "P2 reference",
        "url": "https://www.douyin.com/video/123456789",
        "source": "douyin",
        "reason": "borrow opening",
        "role": "selling",
    }
    return {
        "id": TASK_ID,
        "productName": "P2 product",
        "productUrl": "https://example.com/product",
        "specification": "",
        "creators": ["P2 creator"],
        "scriptCount": 1,
        "brief": "",
        "stage": "creator",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 1, "buyin": valid_buyin("https://example.com/product", "p2_product")},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [candidate],
        "benchmarksApproved": True,
        "approvedBenchmarkIds": ["p2_ref"],
        "approvedBy": "owner",
        "approvedAt": now,
        "benchmarkJudgments": [
            {
                "benchmarkId": "p2_ref",
                "verdict": "accepted",
                "reason": "adopt",
                "use": True,
                "id": "p2_j1",
                "actor": "owner",
                "at": now,
                "taskRevision": 1,
                "candidate": candidate,
                "productName": "P2 product",
                "creators": ["P2 creator"],
            }
        ],
        "importedBenchmarks": {"source": "feishu", "importedAt": now, "candidates": [candidate], "sourceRecordIds": []},
        "creatorAnalysis": [{"creator": "P2 creator", "summary": "fit", "videoUrls": ["https://www.douyin.com/video/987654321"]}],
        "creatorAnalysisComplete": True,
        "scriptIds": [],
        "events": [],
        "createdBy": "owner",
        "createdAt": now,
        "updatedAt": now,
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


async def db_cleanup(dsn: str, script_id: str | None, viewer_id: str | None) -> None:
    conn = await asyncpg.connect(dsn)
    if script_id:
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"script-task:{script_id}")
        await conn.execute("DELETE FROM script_versions WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
    if viewer_id:
        await conn.execute("DELETE FROM sessions WHERE user_id = $1", viewer_id)
        await conn.execute("DELETE FROM casbin_rule WHERE v0 = $1", f"user:{viewer_id}")
        await conn.execute("DELETE FROM auth_events WHERE user_id = $1", viewer_id)
        await conn.execute("DELETE FROM users WHERE id = $1", viewer_id)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", TASK_ID)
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
    origin = {"Origin": args.base}

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    asyncio.run(db_setup(dsn))
    created_id = None
    viewer_email = f"p2_viewer_{secrets.token_hex(3)}@example.com"
    viewer_id = None
    try:
        with httpx.Client(base_url=args.base, timeout=15) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            workbench = admin.get("/api/workbench")
            check(workbench.status_code == 200, "workbench status")
            body = workbench.json()
            check(len(body.get("scripts", [])) >= 10, "seed scripts missing")
            check(len(body.get("rules", [])) >= 4, "workflow rules missing")

            first = body["scripts"][0]["id"]
            check(admin.get(f"/api/scripts/{first}").status_code == 200, "script detail")

            response = admin.post(
                "/api/scripts",
                json={
                    "title": "no task",
                    "creator": "no task creator",
                    "product": "no task product",
                    "segments": [{"id": "x1", "label": "01", "mode": "speech", "speech": "test", "visual": ""}],
                },
                headers=origin,
            )
            check(response.status_code == 409, f"gate should reject, got {response.status_code}")

            response = admin.post(
                "/api/scripts",
                json={
                    "title": "P2 script",
                    "creator": "P2 creator",
                    "product": "P2 product",
                    "referenceUrl": "https://www.douyin.com/video/123456789",
                    "segments": [{"id": "p2_s1", "label": "01", "mode": "speech", "speech": "line", "visual": ""}],
                },
                headers=origin,
            )
            check(response.status_code == 201, f"create script {response.status_code}")
            created = response.json()["script"]
            created_id = created["id"]
            check(created["version"] == 1 and created["status"] == "needs_work", "created script shape")

            response = admin.post(
                "/api/users",
                json={"email": viewer_email, "name": "P2 Viewer", "password": "p2-viewer-password", "roles": ["employee"]},
                headers=origin,
            )
            check(response.status_code in (200, 201), f"create viewer {response.status_code}")
            viewer_id = response.json()["user"]["id"]

        with httpx.Client(base_url=args.base, timeout=15) as viewer:
            check(viewer.post("/api/session", json={"email": viewer_email, "password": "p2-viewer-password"}, headers=origin).status_code == 200, "viewer login")
            check(viewer.get("/api/workbench").status_code == 403, "employee cannot read legacy workbench")
            response = viewer.post(
                "/api/scripts",
                json={
                    "title": "forbidden",
                    "creator": "P2 creator",
                    "product": "P2 product",
                    "segments": [{"id": "v1", "label": "01", "mode": "speech", "speech": "line", "visual": ""}],
                },
                headers=origin,
            )
            check(response.status_code == 403, f"viewer create should be 403, got {response.status_code}")
    finally:
        asyncio.run(db_cleanup(dsn, created_id, viewer_id))

    print("p2 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
