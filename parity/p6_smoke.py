#!/usr/bin/env python3
"""P6 smoke test: product tasks, benchmark judgments, collection protocol, gate."""

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import asyncpg
import httpx

PRODUCT = "P6 product"
CREATOR = "P6 creator"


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


def yesterday() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8) - timedelta(days=1)).date().isoformat()


def basis(product_url: str, category: str = "面霜") -> dict:
    observed = today()
    top10 = [
        {
            "rank": index + 1,
            "videoId": str(100 + index),
            "url": f"https://www.douyin.com/video/{100 + index}",
            "creator": f"达人{index + 1}",
            "matched": True,
            "exclusionReason": "",
        }
        for index in range(10)
    ]
    transcripts = {
        "101": "开场先说痛点，再说面霜的质地。",
        "102": "我用了一个月，脸确实没那么干了。",
        "103": "上脸不油，吸收很快。",
    }
    analyzed = [
        {
            "videoId": video_id,
            "transcript": text,
            "transcriptEvidenceUrl": "https://example.com/transcript",
        }
        for video_id, text in transcripts.items()
    ]
    points = [
        {
            "id": "p6_main",
            "kind": "main",
            "name": "保湿不干",
            "searchTerm": "面霜 保湿",
            "rationale": "两条原片都强调保湿",
            "quotes": [
                {"videoId": "101", "text": "开场先说痛点", "context": "开场"},
                {"videoId": "102", "text": "脸确实没那么干了", "context": "使用感受"},
            ],
        },
        {
            "id": "p6_support_1",
            "kind": "support",
            "name": "质地",
            "searchTerm": "面霜 质地",
            "rationale": "质地决定上脸感受",
            "quotes": [{"videoId": "101", "text": "面霜的质地", "context": "产品介绍"}],
        },
        {
            "id": "p6_support_2",
            "kind": "support",
            "name": "吸收快",
            "searchTerm": "面霜 吸收",
            "rationale": "快速吸收是常见顾虑",
            "quotes": [{"videoId": "103", "text": "吸收很快", "context": "上脸感受"}],
        },
    ]
    keyword_specs = [
        ("痛点", "101", "痛点"),
        ("质地", "101", "感受"),
        ("面霜", "101", "品类"),
        ("一个月", "102", "场景"),
        ("没那么干", "102", "功效"),
        ("不油", "103", "感受"),
        ("吸收很快", "103", "功效"),
        ("上脸", "103", "场景"),
    ]
    keywords = [
        {
            "rank": index + 1,
            "term": term,
            "count": 20 - index * 2,
            "category": keyword_category,
            "videos": [video_id],
            "quotes": [{"videoId": video_id, "text": term}],
        }
        for index, (term, video_id, keyword_category) in enumerate(keyword_specs)
    ]
    return {
        "productUrl": product_url,
        "productId": "p6_product_id",
        "category": category,
        "observedOn": observed,
        "rankingEvidence": {
            "url": "https://example.com/buyin",
            "selectedWindow": "近30天",
            "metric": "结算金额",
            "ariaSort": "descending",
        },
        "top10": top10,
        "analyzed": analyzed,
        "points": points,
        "keywords": keywords,
        "transitionNotes": "先讲痛点，再用使用感受证明。",
        "mediaGaps": ["缺使用前后对比画面"],
    }


def douyin(category: str = "面霜") -> dict:
    observed = today()
    published = yesterday()
    search_url = "https://www.douyin.com/search/" + quote(category, safe="")
    results = [
        {
            "videoId": str(200 + index),
            "url": f"https://www.douyin.com/video/{200 + index}",
            "title": f"候选 {index + 1}",
            "creator": f"候选达人{index + 1}",
            "query": category,
            "likes": 1000 - index,
            "publishedOn": published,
            "followers": 1000,
            "contentType": "ugc",
            "shoppingCart": True,
            "structure": [
                {"label": "开场", "keep": True, "reason": "痛点开场"},
                {"label": "产品展示", "keep": True},
                {"label": "无关收尾", "keep": False, "reason": "与本产品无关"},
            ],
            "shoppingEvidenceUrl": f"https://www.douyin.com/video/{200 + index}?modal_id={200 + index}",
            "metricsEvidenceUrl": "https://example.com/metrics",
            "openingText": "开场痛点",
            "visual": "产品特写",
            "reason": "开场结构可借鉴",
            "role": "hook" if index < 2 else "selling",
            "duplicateNote": "",
        }
        for index in range(50)
    ]
    return {
        "sellingRevision": 1,
        "observedOn": observed,
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": [
            {
                "query": category,
                "searchUrl": search_url,
                "evidenceUrl": "https://example.com/search",
                "observedOn": observed,
            }
        ],
        "results": results,
    }


def media(basis_value: dict) -> dict:
    analyzed = [
        {
            **item,
            "durationSeconds": 60,
            "sourceSHA256": "b" * 64,
            "frameTimes": [0, 1, 2],
            "localTimedTranscript": f"[00:00] {item['transcript']}",
        }
        for item in basis_value["analyzed"]
    ]
    points = [
        {
            **point,
            "quotes": [
                {**quote_value, "startSeconds": 0, "endSeconds": 5, "visual": "对应画面"}
                for quote_value in point["quotes"]
            ],
        }
        for point in basis_value["points"]
    ]
    return {
        "productUrl": basis_value["productUrl"],
        "productId": basis_value["productId"],
        "observedOn": basis_value["observedOn"],
        "rankingEvidence": basis_value["rankingEvidence"],
        "top10": basis_value["top10"],
        "analyzed": analyzed,
        "points": points,
        "keywords": basis_value["keywords"],
        "transitionNotes": basis_value["transitionNotes"],
        "coverage": "已核听核看全部三条原片",
    }


async def db_cleanup(dsn: str, task_ids: list[str], script_ids: list[str]) -> None:
    conn = await asyncpg.connect(dsn)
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
    await conn.close()


def mcp(client: httpx.Client, token: str, name: str, arguments: dict) -> tuple[bool, dict]:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers={"Authorization": f"Bearer {token}"},
    )
    result = response.json()["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def collection(client: httpx.Client, token: str, payload: dict) -> httpx.Response:
    return client.post(
        "/api/rpa", json=payload, headers={"Authorization": f"Bearer {token}"}
    )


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
    check(bool(mcp_token) and bool(worker_token), "MCP_TOKEN or REWRITE_WORKER_TOKEN missing")
    origin = {"Origin": args.base}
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

            created = admin.post(
                "/api/product-tasks",
                json={
                    "productName": PRODUCT,
                    "productUrl": "https://example.com/p6-product",
                    "specification": "单瓶装",
                    "creators": [CREATOR],
                    "scriptCount": 1,
                    "brief": "先讲保湿",
                },
                headers=origin,
            )
            check(created.status_code == 201, f"create task {created.status_code} {created.text[:200]}")
            task = created.json()["task"]
            task_id = task["id"]
            task_ids.append(task_id)
            check(task["stage"] == "selling_points" and task["revision"] == 1, "task shape")

            error, plan = mcp(admin, mcp_token, "get_product_pipeline", {"taskId": task_id})
            check(not error and plan["step"] == "selling_points", f"pipeline {plan}")

            basis_value = basis("https://example.com/p6-product")
            error, saved = mcp(
                admin,
                mcp_token,
                "save_product_research",
                {
                    "taskId": task_id,
                    "expectedRevision": 1,
                    "action": "research_selling_basis",
                    "payloadJson": json.dumps(basis_value),
                },
            )
            check(not error and saved["task"]["revision"] == 2, f"saving basis {saved}")
            check(saved["task"]["stage"] == "douyin_search", "basis moves to douyin_search")

            error, plan = mcp(admin, mcp_token, "get_product_pipeline", {"taskId": task_id})
            check(not error and plan["step"] == "douyin_search" and plan["queries"], "pipeline queries")

            error, searched = mcp(
                admin,
                mcp_token,
                "save_product_research",
                {
                    "taskId": task_id,
                    "expectedRevision": 2,
                    "action": "research_douyin",
                    "payloadJson": json.dumps(douyin()),
                },
            )
            check(not error, f"saving douyin {searched}")
            check(searched["task"]["stage"] == "benchmarks", "douyin moves to benchmarks")
            check(len(searched["task"]["benchmarks"]) == 50, "search candidates appended")

            detail = admin.get(f"/api/product-tasks/{task_id}").json()
            check(detail["pipeline"]["step"] == "benchmarks", "detail pipeline step")
            revision = detail["task"]["revision"]
            benchmark_ids = [item["id"] for item in detail["task"]["benchmarks"][:2]]

            error, forbidden = mcp(
                admin,
                mcp_token,
                "update_product_task",
                {
                    "taskId": task_id,
                    "update": {
                        "action": "judge_benchmarks",
                        "expectedRevision": revision,
                        "decisions": [
                            {"benchmarkId": benchmark_ids[0], "verdict": "accepted", "reason": "可借用", "use": True}
                        ],
                    },
                },
            )
            check(error and forbidden.get("status") == 403, f"MCP judge forbidden {forbidden}")

            judged = admin.patch(
                f"/api/product-tasks/{task_id}",
                json={
                    "expectedRevision": revision,
                    "action": "judge_benchmarks",
                    "decisions": [
                        {"benchmarkId": benchmark_ids[0], "verdict": "accepted", "reason": "开场可借鉴", "use": True},
                        {"benchmarkId": benchmark_ids[1], "verdict": "accepted", "reason": "结构可借鉴", "use": True},
                    ],
                },
                headers=origin,
            )
            check(judged.status_code == 200, f"judge {judged.status_code} {judged.text[:200]}")
            judged_task = judged.json()["task"]
            check(judged_task["approvedBenchmarkIds"] == benchmark_ids, "approval recorded")
            check(judged_task["stage"] == "creator", "judge moves to creator")

            adapted = admin.patch(
                f"/api/product-tasks/{task_id}",
                json={
                    "expectedRevision": judged_task["revision"],
                    "action": "creator",
                    "items": [
                        {
                            "creator": CREATOR,
                            "summary": "口播节奏稳，适合痛点开场",
                            "videoUrls": ["https://www.douyin.com/video/999999"],
                        }
                    ],
                    "complete": True,
                },
                headers=origin,
            )
            check(adapted.status_code == 200, f"creator {adapted.status_code}")
            check(adapted.json()["task"]["stage"] == "scripts", "creator complete")

            supplemented = collection(
                admin,
                worker_token,
                {
                    "action": "supplement_media",
                    "taskId": task_id,
                    "expectedRevision": adapted.json()["task"]["revision"],
                    "sellingRevision": 1,
                    "media": media(basis_value),
                },
            )
            check(supplemented.status_code == 200, f"supplement {supplemented.status_code} {supplemented.text[:200]}")
            revision = supplemented.json()["task"]["revision"]

            approved_url = next(
                item["url"] for item in supplemented.json()["task"]["benchmarks"] if item["id"] == benchmark_ids[0]
            )
            script = admin.post(
                "/api/scripts",
                json={
                    "taskId": task_id,
                    "title": "P6 script",
                    "creator": CREATOR,
                    "product": PRODUCT,
                    "referenceUrl": approved_url,
                    "segments": [{"id": "p6_s1", "label": "01", "mode": "口播", "speech": "开场。", "visual": ""}],
                },
                headers=origin,
            )
            check(script.status_code == 201, f"create script {script.status_code} {script.text[:200]}")
            script_id = script.json()["script"]["id"]
            script_ids.append(script_id)

            linked = admin.patch(
                f"/api/product-tasks/{task_id}",
                json={
                    "expectedRevision": revision,
                    "action": "scripts",
                    "scriptIds": [script_id],
                },
                headers=origin,
            )
            check(linked.status_code == 200 and linked.json()["task"]["stage"] == "completed", f"link script {linked.text[:200]}")

            check(collection(admin, "wrong", {"action": "next"}).status_code == 401, "collection auth")
            caps = collection(admin, worker_token, {"action": "capabilities"})
            check(caps.status_code == 200 and caps.json()["requiredCandidates"] == 50, "capabilities")
            queue = collection(admin, worker_token, {"action": "next"})
            check(queue.status_code == 200 and not any(item["id"] == task_id for item in queue.json()["pending"]), "completed task skipped")

            second = admin.post(
                "/api/product-tasks",
                json={
                    "productName": "P6 collection",
                    "productUrl": "https://example.com/p6-collection",
                    "specification": "",
                    "creators": [CREATOR],
                    "scriptCount": 1,
                },
                headers=origin,
            ).json()["task"]
            task_ids.append(second["id"])
            claimed = collection(admin, worker_token, {"action": "claim", "taskId": second["id"]})
            check(claimed.status_code == 200, f"claim {claimed.status_code}")
            token = claimed.json()["token"]
            progress = collection(
                admin,
                worker_token,
                {
                    "action": "save",
                    "taskId": second["id"],
                    "token": token,
                    "update": {
                        "action": "research_progress",
                        "expectedRevision": 1,
                        "payload": {"step": "selling_points", "state": "running", "message": "正在采集"},
                    },
                },
            )
            check(progress.status_code == 200, f"collection save {progress.status_code} {progress.text[:200]}")
            released = collection(
                admin,
                worker_token,
                {
                    "action": "release",
                    "taskId": second["id"],
                    "token": token,
                    "blocked": True,
                    "message": "缺抖音搜索证据",
                },
            )
            check(released.status_code == 200, "release")
            queue = collection(admin, worker_token, {"action": "next"}).json()
            check(
                any(item["id"] == second["id"] and item.get("message") == "缺抖音搜索证据" for item in queue["blocked"]),
                "blocked task appears in queue",
            )

            third = admin.post(
                "/api/product-tasks",
                json={
                    "productName": "P6 commit",
                    "productUrl": "https://example.com/p6-commit",
                    "specification": "",
                    "creators": [CREATOR],
                    "scriptCount": 1,
                },
                headers=origin,
            ).json()["task"]
            task_ids.append(third["id"])
            committed = collection(
                admin,
                worker_token,
                {
                    "action": "commit",
                    "taskId": third["id"],
                    "expectedRevision": 1,
                    "basis": basis("https://example.com/p6-commit"),
                    "search": douyin(),
                },
            )
            check(committed.status_code == 200, f"commit {committed.status_code} {committed.text[:200]}")
            check(committed.json()["task"]["stage"] == "benchmarks", "commit stage")
            check(len(committed.json()["task"]["benchmarks"]) == 50, "commit candidates")
    finally:
        asyncio.run(db_cleanup(dsn, task_ids, script_ids))

    print("p6 smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
