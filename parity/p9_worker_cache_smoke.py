#!/usr/bin/env python3
"""P9 worker audit cache smoke: a passed audit is reused across worker instances."""

import importlib.util
import os
import sys
import tempfile
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import p9_worker_smoke as base

ROOT = base.ROOT


class PassAuditStub(base.StubModel):
    def _review(self, prompt: str) -> dict:
        if prompt.startswith("本地终审"):
            self.server.audit_calls += 1
            self.server.audit_returned = True
        return super()._review(prompt)


def load_worker_module():
    spec = importlib.util.spec_from_file_location("mcn_worker", ROOT / "services/worker/python/mcn_worker.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def make_worker(mw, runs_dir: Path, ollama: str):
    config = mw.Config(
        site="http://127.0.0.1:8000",
        token="cache-smoke",
        provider="ollama",
        base_url=ollama,
        api_key="",
        model="stub-model",
        once=True,
        timeout=30,
        audit_rounds=1,
        runs_dir=runs_dir,
        database_url=os.environ.get("DATABASE_URL", ""),
    )
    return mw.Worker(config)


def main() -> int:
    mw = load_worker_module()
    runs_dir = Path(tempfile.mkdtemp(prefix="p9-worker-cache-"))
    stub = ThreadingHTTPServer(("127.0.0.1", 0), PassAuditStub)
    stub.audit_calls = 0
    stub.audit_returned = False
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    ollama = f"http://127.0.0.1:{stub.server_address[1]}"

    feedback = [
        {
            "id": "f1",
            "segmentId": "s1",
            "reason": "开场太泛",
            "proposedText": "新句子",
            "proposedVisual": "",
            "status": "submitted",
        }
    ]
    segments = [{"id": "s1", "label": "01", "mode": "口播", "speech": "新句子", "visual": ""}]
    state = {
        "scriptId": "cache_script_" + uuid.uuid4().hex,
        "version": 1,
        "feedbackIds": ["f1"],
        "feedback": feedback,
        "segments": segments,
        "material": {"facts": "", "references": [], "context": [], "tasks": [], "memories": []},
        "rules": [],
    }
    try:
        first = make_worker(mw, runs_dir, ollama)
        audit, prompt, usage = first._audit_cached(state)
        base.check(audit["verdict"] == "pass", "first audit verdict")
        base.check(prompt.startswith("本地终审"), "audit prompt")
        base.check(usage.get("outputTokens") == 20, "audit usage")
        base.check(stub.audit_calls == 1, f"audit calls {stub.audit_calls}")

        second = make_worker(mw, runs_dir, ollama)
        cached_audit, cached_prompt, cached_usage = second._audit_cached(state)
        base.check(cached_audit["summary"] == audit["summary"], "cached audit summary")
        base.check(cached_prompt == prompt, "cached prompt")
        base.check(cached_usage.get("outputTokens") == 20, "cached usage")
        base.check(stub.audit_calls == 1, f"cache miss: {stub.audit_calls} audit calls")

        changed = {**state, "segments": [{"id": "s1", "label": "01", "mode": "口播", "speech": "另一种写法", "visual": ""}]}
        second._audit_cached(changed)
        base.check(stub.audit_calls == 2, f"changed draft should audit: {stub.audit_calls}")
    finally:
        stub.shutdown()

    print("p9 worker cache smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
