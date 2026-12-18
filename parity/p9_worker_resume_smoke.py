#!/usr/bin/env python3
"""P9 worker resume smoke: a failed review must resume from the checkpoint.

First run: generation succeeds, review gets a model error, the job fails.
Second run: same claim resumes at review; generation must not run again.
"""

import argparse
import asyncio
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx

import p9_worker_smoke as base


class ResumeStub(base.StubModel):
    def _failure(self, schema: str, prompt: str) -> bool:
        if prompt.startswith("本地初审") and getattr(self.server, "fail_review", False):
            self.server.review_failures += 1
            return True
        return False

    def _patch(self, prompt: str) -> dict:
        self.server.generation_calls += 1
        return super()._patch(prompt)

    def _review(self, prompt: str) -> dict:
        if prompt.startswith("本地初审"):
            self.server.review_calls += 1
        elif prompt.startswith("本地终审"):
            self.server.audit_calls += 1
            # This smoke isolates resume: audits pass immediately, no audit repair.
            self.server.audit_returned = True
        return super()._review(prompt)


def run_worker(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(base.ROOT / "services/worker/python/mcn_worker.py")],
        cwd=base.ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    base.load_env(args.env)
    worker_token = os.environ.get("REWRITE_WORKER_TOKEN", "").strip()
    mcp_token = os.environ.get("MCP_TOKEN", "").strip()
    base.check(bool(worker_token) and bool(mcp_token), "tokens missing")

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
    task_id = f"task_p9res_{run}"
    script_id = f"p9res_{run}"
    run_dir = Path(tempfile.mkdtemp(prefix="p9-worker-resume-"))
    stub = ThreadingHTTPServer(("127.0.0.1", 0), ResumeStub)
    stub.generation_calls = 0
    stub.review_calls = 0
    stub.audit_calls = 0
    stub.review_failures = 0
    stub.audit_returned = False
    stub.fail_review = True
    thread = threading.Thread(target=stub.serve_forever, daemon=True)
    thread.start()
    origin = {"Origin": args.base}
    env = {
        **os.environ,
        "WORKER_SITE": args.base,
        "REWRITE_WORKER_TOKEN": worker_token,
        "OLLAMA_BASE_URL": f"http://127.0.0.1:{stub.server_address[1]}",
        "LOCAL_MODEL": "stub-model",
        "WORKER_ONCE": "1",
        "WORKER_TIMEOUT": "60",
        "WORKER_AUDIT_ROUNDS": "1",
        "WORKER_RUNS_DIR": str(run_dir),
    }
    asyncio.run(base.db_setup(task_id))
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            base.check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            error, created = base.mcp(admin, mcp_token, "create_script_draft", base.draft_payload(task_id, script_id))
            base.check(not error, f"create draft {created}")
            feedback = admin.post(
                "/api/feedback",
                json={
                    "scriptId": script_id,
                    "segmentId": "w_s1",
                    "baseVersion": 1,
                    "proposedText": base.PROPOSED,
                    "proposedVisual": "",
                    "reason": "开场太泛，给具体场景",
                    "tags": ["开场"],
                    "referenceUrl": "https://www.douyin.com/video/7000000000000000001",
                },
                headers=origin,
            )
            base.check(feedback.status_code == 201, f"feedback {feedback.status_code}")

        first = run_worker(env)
        base.check(first.returncode == 0, f"first worker exit {first.returncode}\n{first.stdout}\n{first.stderr}")
        base.check(stub.generation_calls == 1, f"first run generations {stub.generation_calls}")
        base.check(stub.review_failures == 1, f"first run review failures {stub.review_failures}")
        base.check((run_dir / "checkpoints.sqlite").exists(), "checkpoint database missing")

        with httpx.Client(base_url=args.base, timeout=30) as admin:
            admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin)
            pending = admin.get(f"/api/scripts/{script_id}").json()
            base.check(pending["script"]["version"] == 1, "script must not change after review failure")
            base.check(pending["feedback"][0]["status"] == "submitted", "feedback stays submitted")

        stub.fail_review = False
        second = run_worker(env)
        base.check(second.returncode == 0, f"second worker exit {second.returncode}\n{second.stdout}\n{second.stderr}")
        base.check(stub.generation_calls == 1, f"resume regenerated the draft: {stub.generation_calls} generation calls")
        base.check(stub.review_calls >= 1 and stub.audit_calls >= 1, "resume did not run review and audit")

        with httpx.Client(base_url=args.base, timeout=30) as admin:
            admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin)
            detail = admin.get(f"/api/scripts/{script_id}").json()
            base.check(detail["script"]["version"] == 2, f"version {detail['script']['version']}")
            base.check(detail["script"]["segments"][0]["speech"] == base.PROPOSED, "rewrite applied")
            base.check(detail["feedback"][0]["status"] == "resolved", "feedback resolved")
    finally:
        stub.shutdown()
        asyncio.run(base.db_cleanup(task_id, [script_id]))

    print("p9 worker resume smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
