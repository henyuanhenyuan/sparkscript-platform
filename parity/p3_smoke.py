#!/usr/bin/env python3
"""P3 smoke test: sentence split, locks, feedback submit/edit, and reviews."""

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

TASK_ID = "task_p3_fixture"
SCRIPT_TITLE = "P3 script"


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
        "id": "p3_ref",
        "title": "P3 reference",
        "url": "https://www.douyin.com/video/123456789",
        "source": "douyin",
        "reason": "borrow opening",
        "role": "selling",
    }
    return {
        "id": TASK_ID,
        "productName": "P3 product",
        "productUrl": "https://example.com/product",
        "specification": "",
        "creators": ["P3 creator"],
        "scriptCount": 1,
        "brief": "",
        "stage": "creator",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 1, "buyin": valid_buyin("https://example.com/product", "p3_product")},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [candidate],
        "benchmarksApproved": True,
        "approvedBenchmarkIds": ["p3_ref"],
        "approvedBy": "owner",
        "approvedAt": now,
        "benchmarkJudgments": [
            {
                "benchmarkId": "p3_ref",
                "verdict": "accepted",
                "reason": "adopt",
                "use": True,
                "id": "p3_j1",
                "actor": "owner",
                "at": now,
                "taskRevision": 1,
                "candidate": candidate,
                "productName": "P3 product",
                "creators": ["P3 creator"],
            }
        ],
        "importedBenchmarks": {"source": "feishu", "importedAt": now, "candidates": [candidate], "sourceRecordIds": []},
        "creatorAnalysis": [{"creator": "P3 creator", "summary": "fit", "videoUrls": ["https://www.douyin.com/video/987654321"]}],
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


async def insert_draft(dsn: str, script_id: str, segment_id: str, author_id: str) -> str:
    conn = await asyncpg.connect(dsn)
    feedback_id = f"feedback_p3_draft_{secrets.token_hex(3)}"
    await conn.execute(
        """
        INSERT INTO feedback (
            id, script_id, segment_id, base_version, original_text, proposed_text,
            proposed_visual, reason, tags, author_name, author_session_id, status,
            revision, created_at, updated_at
        ) VALUES ($1, $2, $3, 2, '卖点一。', '旧草稿文案', '', '旧草稿意见', '[]', 'admin', $4, 'draft', 1, $5, $5)
        """,
        feedback_id,
        script_id,
        segment_id,
        author_id,
        "2026-11-26T00:00:00.000Z",
    )
    await conn.close()
    return feedback_id


async def db_cleanup(dsn: str, script_id: str | None, viewer_id: str | None) -> None:
    conn = await asyncpg.connect(dsn)
    if script_id:
        await conn.execute("DELETE FROM rewrite_jobs WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM reviews WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM feedback WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM script_versions WHERE script_id = $1", script_id)
        await conn.execute("DELETE FROM app_meta WHERE key LIKE $1", f"%:{script_id}")
        await conn.execute("DELETE FROM app_meta WHERE key = $1", f"script-task:{script_id}")
        await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
    await conn.execute("DELETE FROM product_tasks WHERE id = $1", TASK_ID)
    if viewer_id:
        await conn.execute("DELETE FROM sessions WHERE user_id = $1", viewer_id)
        await conn.execute("DELETE FROM casbin_rule WHERE v0 = $1", f"user:{viewer_id}")
        await conn.execute("DELETE FROM auth_events WHERE user_id = $1", viewer_id)
        await conn.execute("DELETE FROM users WHERE id = $1", viewer_id)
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
    script_id = None
    viewer_id = None
    viewer_email = f"p3_viewer_{secrets.token_hex(3)}@example.com"
    try:
        with httpx.Client(base_url=args.base, timeout=20) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            admin_id = admin.get("/api/session").json()["user"]["id"]

            response = admin.post(
                "/api/scripts",
                json={
                    "taskId": TASK_ID,
                    "title": SCRIPT_TITLE,
                    "creator": "P3 creator",
                    "product": "P3 product",
                    "referenceUrl": "https://www.douyin.com/video/123456789",
                    "segments": [
                        {"id": "p3_s1", "label": "01 开场", "mode": "口播", "speech": "第一句话。第二句话！第三句话？", "visual": "画面一"},
                        {"id": "p3_s2", "label": "02 卖点", "mode": "口播", "speech": "卖点一。卖点二。", "visual": ""},
                    ],
                },
                headers=origin,
            )
            check(response.status_code == 201, f"create script {response.status_code}")
            created = response.json()["script"]
            script_id = created["id"]
            check(created["version"] == 1 and not created.get("sentenceMode"), "fresh script shape")

            response = admin.post(f"/api/scripts/{script_id}/sentences", json={"action": "prepare"}, headers=origin)
            check(response.status_code == 200, f"prepare {response.status_code}")
            prepared = response.json()["script"]
            check(prepared["version"] == 2 and prepared.get("sentenceMode") is True, "prepare bumps version and flags sentence mode")
            ids = [segment["id"] for segment in prepared["segments"]]
            check(ids == ["p3_s1_line_1", "p3_s1_line_2", "p3_s1_line_3", "p3_s2_line_1", "p3_s2_line_2"], f"split ids {ids}")
            check(prepared["segments"][0]["speech"] == "第一句话。", "split keeps punctuation")
            check(prepared["segments"][3]["label"] == "02 卖点 · 1", "split labels")

            response = admin.post(f"/api/scripts/{script_id}/sentences", json={"action": "prepare"}, headers=origin)
            check(response.json()["script"]["version"] == 2, "prepare is idempotent")

            response = admin.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "p3_s1_line_1",
                    "baseVersion": 2,
                    "proposedText": "第三句话。",
                    "proposedVisual": "",
                    "reason": "开场太散",
                    "tags": ["AI腔", "啰嗦"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            check(response.status_code == 201, f"feedback {response.status_code}")
            feedback = response.json()["feedback"]
            check(feedback["status"] == "submitted" and feedback["revision"] == 1, "feedback shape")
            check(feedback["originalText"] == "第一句话。", "feedback keeps original sentence")

            detail = admin.get(f"/api/scripts/{script_id}").json()
            check(detail["script"]["status"] == "in_review", "feedback moves script to in_review")
            check(detail["feedback"][0]["canReview"] is True, "own submitted feedback can be reviewed")

            response = admin.post(
                "/api/scripts/" + script_id + "/sentences",
                json={"action": "lock", "segmentId": "p3_s1_line_2", "expectedVersion": 2, "locked": True},
                headers=origin,
            )
            check(response.status_code == 200, f"lock {response.status_code}")
            check([lock["segmentId"] for lock in response.json()["script"]["sentenceLocks"]] == ["p3_s1_line_2"], "lock stored")

            response = admin.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "p3_s1_line_2",
                    "baseVersion": 2,
                    "proposedText": "改这句话",
                    "proposedVisual": "",
                    "reason": "锁定句",
                    "tags": ["AI腔"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            check(response.status_code == 409, f"locked feedback should 409, got {response.status_code}")

            response = admin.post(
                "/api/scripts/" + script_id + "/sentences",
                json={"action": "lock", "segmentId": "p3_s1_line_1", "expectedVersion": 2, "locked": True},
                headers=origin,
            )
            check(response.status_code == 409, f"lock with submitted feedback should 409, got {response.status_code}")

            response = admin.post(
                "/api/reviews",
                json={"scriptId": script_id, "feedbackIds": [feedback["id"]]},
                headers=origin,
            )
            check(response.status_code == 201, f"review {response.status_code}")
            review = response.json()["review"]
            check(review["status"] == "pending" and review["feedbackIds"] == [feedback["id"]], "review shape")

            response = admin.post(
                "/api/reviews",
                json={"scriptId": script_id, "feedbackIds": [feedback["id"]]},
                headers=origin,
            )
            check(response.status_code == 200, f"repeated review should reuse, got {response.status_code}")
            check(response.json()["review"]["id"] == review["id"], "repeated review returns existing")

            draft_id = asyncio.run(insert_draft(dsn, script_id, "p3_s2_line_1", admin_id))
            response = admin.patch(
                f"/api/feedback/{draft_id}",
                json={
                    "expectedRevision": 1,
                    "proposedText": "新卖点文案",
                    "proposedVisual": "卖点画面",
                    "reason": "补充卖点层次",
                    "tags": ["卖点没讲透"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            check(response.status_code == 200, f"draft edit {response.status_code}")
            edited = response.json()["feedback"]
            check(edited["status"] == "submitted" and edited["revision"] == 2, "draft becomes submitted")

            response = admin.patch(
                f"/api/feedback/{draft_id}",
                json={"expectedRevision": 1, "proposedText": "x", "proposedVisual": "", "reason": "stale", "tags": ["AI腔"], "referenceUrl": "https://www.douyin.com/video/7000000000000000001"},
                headers=origin,
            )
            check(response.status_code == 409, f"stale revision should 409, got {response.status_code}")

            response = admin.post(
                "/api/scripts/" + script_id + "/sentences",
                json={"action": "lock", "segmentId": "p3_s1_line_2", "expectedVersion": 2, "locked": False},
                headers=origin,
            )
            check(response.status_code == 200 and not response.json()["script"]["sentenceLocks"], "unlock")

            response = admin.post(f"/api/scripts/{script_id}/sentences", json={"action": "prepare"}, headers=origin)
            check(response.json()["script"]["version"] == 2, "prepare blocked by pending feedback")

            response = admin.post(
                "/api/users",
                json={"email": viewer_email, "name": "P3 Viewer", "password": "p3-viewer-password", "roles": ["employee"]},
                headers=origin,
            )
            check(response.status_code in (200, 201), f"create viewer {response.status_code}")
            viewer_id = response.json()["user"]["id"]

        with httpx.Client(base_url=args.base, timeout=20) as viewer:
            check(viewer.post("/api/session", json={"email": viewer_email, "password": "p3-viewer-password"}, headers=origin).status_code == 200, "viewer login")
            response = viewer.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "p3_s1_line_3",
                    "baseVersion": 2,
                    "proposedText": "x",
                    "proposedVisual": "",
                    "reason": "forbidden",
                    "tags": [],
                },
                headers=origin,
            )
            check(response.status_code == 403, f"viewer feedback should 403, got {response.status_code}")
            response = viewer.post(f"/api/scripts/{script_id}/sentences", json={"action": "prepare"}, headers=origin)
            check(response.status_code == 403, f"viewer sentences should 403, got {response.status_code}")
    finally:
        asyncio.run(db_cleanup(dsn, script_id, viewer_id))

    print("p3 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
