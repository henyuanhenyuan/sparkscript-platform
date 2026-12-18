#!/usr/bin/env python3
"""P10 rewrite evaluation smoke: stub model should reproduce the reference revision."""

import json
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import p9_worker_smoke as base

ROOT = base.ROOT
EVALUATOR = ROOT / "services/worker/python/evaluate_rewrite.py"


def sample() -> dict:
    system = {"rules": [{"id": "workflow-test", "title": "只改反馈句", "detail": "保持其余句子原样。"}]}
    request = {
        "product": "评估产品",
        "creator": "评估达人",
        "title": "评估脚本",
        "facts": [],
        "references": [],
        "segments": [
            {"id": "s1", "label": "01 开场", "mode": "口播", "speech": "旧句", "visual": "旧画面"},
            {"id": "s2", "label": "02 卖点", "mode": "口播", "speech": "保持不变。", "visual": ""},
        ],
        "feedback": [
            {
                "feedbackId": "f1",
                "segmentId": "s1",
                "reason": "开场太泛",
                "proposedText": "新句",
                "proposedVisual": "",
                "tags": ["开场"],
            }
        ],
    }
    reference = {
        "segments": [
            {"id": "s1", "label": "01 开场", "mode": "口播", "speech": "新句", "visual": ""},
            {"id": "s2", "label": "02 卖点", "mode": "口播", "speech": "保持不变。", "visual": ""},
        ],
        "changeSummary": "按反馈调整开场。",
    }
    return {
        "messages": [
            {"role": "system", "content": json.dumps(system, ensure_ascii=False)},
            {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            {"role": "assistant", "content": json.dumps(reference, ensure_ascii=False)},
        ],
        "metadata": {"scriptId": "eval_script", "fromVersion": 1, "toVersion": 2, "feedbackIds": ["f1"], "createdAt": "2026-11-26T00:00:00.000Z", "author": "smoke"},
    }


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="p10-eval-"))
    dataset = workdir / "rewrite.jsonl"
    dataset.write_text(json.dumps(sample(), ensure_ascii=False) + "\n", encoding="utf-8")
    report_path = workdir / "eval.json"

    stub = ThreadingHTTPServer(("127.0.0.1", 0), base.StubModel)
    stub.audit_returned = True
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(EVALUATOR),
                "--data",
                str(dataset),
                "--out",
                str(report_path),
                "--ollama",
                f"http://127.0.0.1:{stub.server_address[1]}",
                "--model",
                "stub-model",
                "--runs-dir",
                str(workdir / "runs"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
        base.check(result.returncode == 0, f"evaluator exit {result.returncode}\n{result.stdout}\n{result.stderr}")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        summary = report["summary"]
        base.check(summary["samples"] == 1 and summary["valid"] == 1, f"summary {summary}")
        base.check(summary["exactRate"] == 1.0, f"exactRate {summary['exactRate']}")
        base.check(summary["similarity"] == 1.0, f"similarity {summary['similarity']}")
        base.check(summary["employeeCopyRate"] == 1.0, f"employeeCopyRate {summary['employeeCopyRate']}")
        base.check(summary["auditPassRate"] == 1.0, f"auditPassRate {summary['auditPassRate']}")
        row = report["results"][0]
        base.check(row["changedSegments"] == 1 and row["exactChanged"] == 1, "changed segment metrics")
        base.check(row["auditVerdict"] == "pass", "audit verdict")
    finally:
        stub.shutdown()

    print("p10 rewrite eval smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
