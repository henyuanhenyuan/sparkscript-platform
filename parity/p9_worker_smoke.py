#!/usr/bin/env python3
"""P9 worker smoke: run the Python worker end-to-end against a stub model.

Needs LOCAL_AUDIT_ENABLED=true on the API and the usual REWRITE_WORKER_TOKEN.
The stub only replaces Ollama; claim, validation, save, and readback use the
real API and database.
"""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import asyncpg
import httpx

from fixtures import valid_buyin

ROOT = Path(__file__).resolve().parents[1]
SEGMENTS = [
    {"id": "w_s1", "label": "01 开场", "mode": "口播", "speech": "第一句话说清楚。", "visual": "开场画面"},
    {"id": "w_s2", "label": "02 卖点", "mode": "口播", "speech": "卖点要具体。", "visual": ""},
]
PROPOSED = "早起赶时间的人，先看这一步能省多少。"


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


def extract_json(prompt: str, anchor: str) -> dict | None:
    start = prompt.find(anchor)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(prompt[start:])
        return value
    except json.JSONDecodeError:
        return None


class StubModel(BaseHTTPRequestHandler):
    chat_calls = 0

    def log_message(self, *args) -> None:  # keep smoke output clean
        pass

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/show":
            self._json({"capabilities": ["completion"], "details": {}})
            return
        if self.path != "/api/chat":
            self.send_error(404)
            return
        StubModel.chat_calls += 1
        schema = json.dumps(body.get("format") or {})
        prompt = body["messages"][0]["content"]
        if self._failure(schema, prompt):
            self.send_error(500)
            return
        value = self._patch(prompt) if '"edits"' in schema else self._review(prompt)
        content = json.dumps(value, ensure_ascii=False)
        self.send_response(200)
        self.send_header("content-type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write((json.dumps({"message": {"content": content}, "done": False}, ensure_ascii=False) + "\n").encode())
        self.wfile.write(
            (
                json.dumps(
                    {"message": {"content": ""}, "done": True, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 20, "total_duration": 1000}
                )
                + "\n"
            ).encode()
        )
        self.wfile.flush()

    def _failure(self, schema: str, prompt: str) -> bool:
        return False

    def _json(self, value: dict) -> None:
        payload = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _patch(self, prompt: str) -> dict:
        material = extract_json(prompt, '{"product":') or {}
        rows = {row["id"]: row for row in material.get("candidate") or []}
        edits = []
        for feedback in material.get("feedback") or []:
            segment_id = feedback["segmentId"]
            row = rows.get(segment_id) or {"speech": "", "visual": ""}
            speech = feedback.get("proposedText")
            if speech is None and feedback.get("rewriteRequested"):
                speech = (row.get("speech") or "这一段") + "（按反馈重写）"
            edits.append(
                {
                    "id": segment_id,
                    "speech": row.get("speech", "") if speech is None else speech,
                    "visual": feedback.get("proposedVisual", row.get("visual", "")),
                }
            )
        return {"decision": "revise", "changeSummary": "按反馈调整对应句子。", "edits": edits}

    def _review(self, prompt: str) -> dict:
        payload = extract_json(prompt, '{"feedback":') or {"feedback": [], "rows": []}
        rows = {row["id"]: row for row in payload.get("rows") or []}
        audit = prompt.startswith("本地终审")
        if audit and not getattr(self.server, "audit_returned", False):
            self.server.audit_returned = True
            checks = []
            for index, feedback in enumerate(payload.get("feedback") or []):
                row = rows.get(feedback["segmentId"]) or {}
                speech = row.get("speech", "")
                checks.append(
                    {
                        "feedbackId": feedback["feedbackId"],
                        "segmentId": feedback["segmentId"],
                        "met": index > 0,
                        "reason": "开场仍需要更具体的场景。" if index == 0 else "已按反馈改写。",
                        "quote": "" if index == 0 else speech[:12],
                        "field": "speech",
                    }
                )
            return {"verdict": "needs_changes", "summary": "终审退回一轮。", "issues": ["开场需要补充具体场景"], "checks": checks}
        checks = []
        for feedback in payload.get("feedback") or []:
            row = rows.get(feedback["segmentId"]) or {}
            speech = row.get("speech", "")
            checks.append(
                {
                    "feedbackId": feedback["feedbackId"],
                    "segmentId": feedback["segmentId"],
                    "met": True,
                    "reason": "候选稿已按反馈改写。",
                    "quote": speech[:12],
                    "field": "speech",
                }
            )
        return {"verdict": "pass", "summary": "逐条对照候选稿，反馈均已落实。", "issues": [], "checks": checks}


def fixture_task(task_id: str) -> dict:
    now = "2026-11-26T00:00:00.000Z"
    candidate = {
        "id": f"{task_id}_ref",
        "title": "P9 worker reference",
        "url": "https://www.douyin.com/video/123456789",
        "source": "douyin",
        "reason": "borrow opening",
        "role": "selling",
    }
    return {
        "id": task_id,
        "productName": "P9 worker product",
        "productUrl": "https://example.com/product",
        "specification": "",
        "creators": ["P9 worker creator"],
        "scriptCount": 1,
        "brief": "",
        "stage": "creator",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 1, "buyin": valid_buyin("https://example.com/product", "p9w_product")},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [candidate],
        "benchmarksApproved": True,
        "approvedBenchmarkIds": [candidate["id"]],
        "approvedBy": "owner",
        "approvedAt": now,
        "benchmarkJudgments": [
            {
                "benchmarkId": candidate["id"],
                "verdict": "accepted",
                "reason": "adopt",
                "use": True,
                "id": f"{task_id}_j1",
                "actor": "owner",
                "at": now,
                "taskRevision": 1,
                "candidate": candidate,
                "productName": "P9 worker product",
                "creators": ["P9 worker creator"],
            }
        ],
        "importedBenchmarks": {"source": "feishu", "importedAt": now, "candidates": [candidate], "sourceRecordIds": []},
        "creatorAnalysis": [{"creator": "P9 worker creator", "summary": "fit", "videoUrls": ["https://www.douyin.com/video/987654321"]}],
        "creatorAnalysisComplete": True,
        "scriptIds": [],
        "events": [],
        "createdBy": "owner",
        "createdAt": now,
        "updatedAt": now,
    }


def draft_payload(task_id: str, script_id: str) -> dict:
    return {
        "taskId": task_id,
        "scriptId": script_id,
        "title": "P9 worker draft",
        "creator": "P9 worker creator",
        "product": "P9 worker product",
        "segments": [dict(segment) for segment in SEGMENTS],
        "references": [{"name": "对标", "url": "https://www.douyin.com/video/123456789", "scope": "开场借鉴"}],
        "facts": ["面料为真丝"],
    }


async def db_setup(task_id: str) -> None:
    conn = await asyncpg.connect(dsn())
    try:
        await conn.execute("DELETE FROM product_tasks WHERE id = $1", task_id)
        await conn.execute(
            "INSERT INTO product_tasks (id, revision, payload, created_at, updated_at) VALUES ($1, 1, $2, $3, $3)",
            task_id,
            json.dumps(fixture_task(task_id), ensure_ascii=False),
            "2026-11-26T00:00:00.000Z",
        )
    finally:
        await conn.close()


async def db_cleanup(task_id: str, script_ids: list[str]) -> None:
    conn = await asyncpg.connect(dsn())
    try:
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
            await conn.execute("DELETE FROM scripts WHERE id = $1", script_id)
        await conn.execute("DELETE FROM product_tasks WHERE id = $1", task_id)
    finally:
        await conn.close()


def mcp(client: httpx.Client, token: str, name: str, arguments: dict) -> tuple[bool, dict]:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        headers={"Authorization": f"Bearer {token}"},
    )
    result = response.json()["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    worker_token = os.environ.get("REWRITE_WORKER_TOKEN", "").strip()
    mcp_token = os.environ.get("MCP_TOKEN", "").strip()
    check(bool(worker_token), "REWRITE_WORKER_TOKEN missing")
    check(bool(mcp_token), "MCP_TOKEN missing")
    check(os.environ.get("LOCAL_AUDIT_ENABLED", "").lower() in ("1", "true", "yes"), "LOCAL_AUDIT_ENABLED must be true on the API")

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    run = secrets.token_hex(3)
    task_id = f"task_p9w_{run}"
    script_id = f"p9w_{run}"
    run_dir = Path(tempfile.mkdtemp(prefix="p9-worker-"))
    stub = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    thread = threading.Thread(target=stub.serve_forever, daemon=True)
    thread.start()
    stub_url = f"http://127.0.0.1:{stub.server_address[1]}"
    origin = {"Origin": args.base}
    asyncio.run(db_setup(task_id))
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            error, created = mcp(admin, mcp_token, "create_script_draft", draft_payload(task_id, script_id))
            check(not error, f"create draft {created}")
            feedback = admin.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "w_s1",
                    "baseVersion": 1,
                    "proposedText": PROPOSED,
                    "proposedVisual": "",
                    "reason": "开场太泛，给具体场景",
                    "tags": ["开场"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            check(feedback.status_code == 201, f"feedback {feedback.status_code}")

        env = {
            **os.environ,
            "WORKER_SITE": args.base,
            "REWRITE_WORKER_TOKEN": worker_token,
            "OLLAMA_BASE_URL": stub_url,
            "LOCAL_MODEL": "stub-model",
            "WORKER_ONCE": "1",
            "WORKER_TIMEOUT": "60",
            "WORKER_RUNS_DIR": str(run_dir),
        }
        result = subprocess.run(
            [sys.executable, str(ROOT / "services/worker/python/mcn_worker.py")],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        check(result.returncode == 0, f"worker exit {result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}")
        check(StubModel.chat_calls > 0, "stub model received chat")

        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            detail = admin.get(f"/api/scripts/{script_id}")
            check(detail.status_code == 200, "script detail")
            data = detail.json()
            check(data["script"]["version"] == 2, f"version {data['script']['version']}")
            check(data["script"]["status"] == "revision_ready", f"status {data['script']['status']}")
            check(data["script"]["segments"][0]["speech"] == PROPOSED, "proposed speech applied")
            check(data["script"]["segments"][1] == SEGMENTS[1], "untouched segment preserved")
            audit = (data["script"].get("aiCheck") or {}).get("audit") or {}
            check(audit.get("provider") == "local", f"audit provider {audit.get('provider')}")
            check((audit.get("usage") or {}).get("outputTokens") == 20, f"audit usage {audit.get('usage')}")
            resolved = [row for row in data["feedback"] if row["id"] == feedback.json()["feedback"]["id"]]
            check(resolved and resolved[0]["status"] == "resolved", "feedback resolved")
    finally:
        stub.shutdown()
        asyncio.run(db_cleanup(task_id, [script_id]))

    print("p9 worker smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
