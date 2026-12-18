#!/usr/bin/env python3
"""P9 knowledge smoke: reindex, semantic search, RBAC, and the MCP tool."""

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


async def embedding_stats() -> tuple[int, int]:
    conn = await asyncpg.connect(dsn())
    try:
        total = await conn.fetchval("SELECT count(*) FROM knowledge_documents")
        embedded = await conn.fetchval("SELECT count(*) FROM knowledge_documents WHERE embedding IS NOT NULL")
        return int(total), int(embedded)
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


def mcp_call(base: str, token: str, method: str, params: dict | None = None) -> dict:
    response = httpx.post(
        base + "/mcp",
        headers={"Authorization": f"Bearer {token}", "content-type": "application/json"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params else {})},
        timeout=60,
    )
    check(response.status_code == 200, f"MCP {method} {response.status_code}")
    return response.json()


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

    check(httpx.get(args.base + "/api/knowledge").status_code == 401, "knowledge needs login")

    viewer_email = f"p9_kb_viewer_{secrets.token_hex(3)}@example.com"
    viewer_id = None
    try:
        with httpx.Client(base_url=args.base, timeout=180) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")

            started = time.monotonic()
            rebuilt = admin.post("/api/knowledge/reindex")
            check(rebuilt.status_code == 200, f"reindex {rebuilt.status_code}: {rebuilt.text}")
            receipt = rebuilt.json()
            check(receipt["documents"] > 0, "reindex documents")
            check(receipt["embedded"] == receipt["documents"], "force reindex embeds all")
            check(receipt["byKind"]["rule"] > 0, "rules indexed")
            check(receipt["byKind"]["hook"] > 0, "hooks indexed")
            check(receipt["byKind"]["script"] > 0, "scripts indexed")
            check(receipt["byKind"]["standard"] > 0, "decision standards indexed")
            check(receipt["byKind"]["case"] > 0, "calibration cases indexed")
            check(receipt["byKind"]["method"] > 0, "teaching methods indexed")
            print(f"reindex: {receipt['documents']} docs in {time.monotonic() - started:.1f}s")

            search = admin.get("/api/knowledge", params={"q": "开头前三秒怎么抓住注意力", "limit": 5})
            check(search.status_code == 200, f"knowledge search {search.status_code}")
            body = search.json()
            check(len(body["results"]) == 5, "search result count")
            check(all("score" in item and "hybridScore" in item for item in body["results"]), "search scores")
            scores = [item["hybridScore"] for item in body["results"]]
            check(scores == sorted(scores, reverse=True), "hybrid search scores sorted")
            check(
                sum(body["counts"].values()) == body["indexed"] and body["indexed"] >= receipt["documents"],
                "search counts",
            )

            filtered = admin.get("/api/knowledge", params={"q": "对标判断", "kind": "rule", "limit": 3})
            check(filtered.status_code == 200, "filtered search")
            check(all(item["kind"] == "rule" for item in filtered.json()["results"]), "kind filter")
            cases = admin.get("/api/knowledge", params={"q": "开头怎么留住观众", "kind": "case", "limit": 3})
            check(cases.status_code == 200 and len(cases.json()["results"]) == 3, "case search")
            browse = admin.get("/api/knowledge", params={"limit": 3})
            check(browse.status_code == 200 and len(browse.json()["results"]) == 3, "browse without query")
            check(admin.get("/api/knowledge", params={"q": "x", "kind": "nope"}).status_code == 400, "kind validation")

            created = admin.post(
                "/api/users",
                json={"email": viewer_email, "name": "P9 KB Viewer", "password": "p9-kb-viewer-pass", "roles": ["employee"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create viewer {created.status_code}")
            viewer_id = created.json()["user"]["id"]

        with httpx.Client(base_url=args.base, timeout=60) as viewer:
            check(viewer.post("/api/session", json={"email": viewer_email, "password": "p9-kb-viewer-pass"}, headers=origin).status_code == 200, "viewer login")
            check(viewer.get("/api/scripts").status_code == 200, "employee can browse the script library")
            check(viewer.get("/api/knowledge", params={"q": "开头", "kind": "script"}).status_code == 403,
                  "raw vector search requires knowledge.read")
            check(viewer.post("/api/knowledge/reindex").status_code == 403, "viewer cannot reindex")

        total, embedded = asyncio.run(embedding_stats())
        check(total >= receipt["documents"] and embedded == total, "database embeddings")

        token = os.environ.get("MCP_TOKEN", "").strip()
        if token:
            listed = mcp_call(args.base, token, "tools/list")
            names = [tool["name"] for tool in listed["result"]["tools"]]
            check("search_knowledge" in names, "MCP exposes search_knowledge")
            check(len(names) == 16, f"MCP tool count {len(names)}")
            called = mcp_call(
                args.base,
                token,
                "tools/call",
                {"name": "search_knowledge", "arguments": {"query": "开头怎么留人", "limit": 3}},
            )
            payload = json.loads(called["result"]["content"][0]["text"])
            check(len(payload["results"]) == 3, "MCP search results")
            check("contentNotice" in payload, "MCP content notice")
        else:
            print("MCP_TOKEN not set; skipped MCP tool check")
    finally:
        asyncio.run(db_cleanup_user(viewer_id))

    print("p9 knowledge smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
