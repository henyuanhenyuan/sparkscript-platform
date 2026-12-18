#!/usr/bin/env python3
"""Run every parity smoke in order and write a report.

    python parity/run_all.py --base http://127.0.0.1:8000 --env .env
    python parity/run_all.py --only worker_cache,rewrite_eval
    python parity/run_all.py --include-model --out var/smoke-report.json
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARITY = ROOT / "parity"

# name, script, kind: api (needs --base/--env), model (needs Ollama), local (no server)
SMOKES = [
    ("rbac", "rbac_smoke.py", "rbac"),
    ("password", "password_smoke.py", "api"),
    ("session", "session_smoke.py", "api"),
    ("role", "role_smoke.py", "api"),
    ("model_settings", "model_settings_smoke.py", "api"),
    ("p2", "p2_smoke.py", "api"),
    ("p3", "p3_smoke.py", "api"),
    ("p4", "p4_smoke.py", "api"),
    ("p5", "p5_smoke.py", "api"),
    ("p6", "p6_smoke.py", "api"),
    ("p7", "p7_smoke.py", "api"),
    ("p9", "p9_smoke.py", "api"),
    ("knowledge", "p9_knowledge_smoke.py", "model"),
    ("worker", "p9_worker_smoke.py", "api"),
    ("worker_resume", "p9_worker_resume_smoke.py", "api"),
    ("memory", "p9_memory_smoke.py", "api"),
    ("worker_cache", "p9_worker_cache_smoke.py", "local"),
    ("rewrite_eval", "p10_rewrite_eval_smoke.py", "local"),
    ("libraries", "p11_libraries_smoke.py", "api"),
    ("p12_api", "p12_api_smoke.py", "api"),
]


def command(kind: str, script: str, args) -> list[str]:
    base = [sys.executable, str(PARITY / script)]
    if kind in ("api", "model"):
        flags = ["--base", args.base, "--env", args.env]
        if script != "p12_api_smoke.py":
            flags.extend(["--email", args.email, "--password", args.password])
        return base + flags
    if kind == "env":
        return base + ["--env", args.env]
    if kind == "rbac":
        return base + ["--base", args.base, "--email", args.email, "--password", args.password]
    return base


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    parser.add_argument("--include-model", action="store_true", help="also run knowledge (needs Ollama bge-m3)")
    parser.add_argument("--only", default=None, help="comma-separated smoke names")
    parser.add_argument("--stop-on-fail", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    selected = {name.strip() for name in args.only.split(",")} if args.only else None
    results = []
    started_all = time.time()
    for name, script, kind in SMOKES:
        if selected and name not in selected:
            continue
        if kind == "model" and not args.include_model and not selected:
            results.append({"name": name, "status": "skipped", "seconds": 0.0, "detail": "需要 --include-model"})
            continue
        started = time.time()
        try:
            result = subprocess.run(
                command(kind, script, args),
                cwd=ROOT,
                env={**os.environ},
                capture_output=True,
                text=True,
                timeout=900,
            )
            seconds = round(time.time() - started, 1)
            output = (result.stdout + result.stderr).strip()
            if result.returncode == 0:
                results.append({"name": name, "status": "pass", "seconds": seconds, "detail": ""})
                print(f"[pass] {name} ({seconds}s)")
            else:
                results.append({"name": name, "status": "fail", "seconds": seconds, "detail": output[-4000:]})
                print(f"[fail] {name} ({seconds}s)\n{output[-800:]}")
                if args.stop_on_fail:
                    break
        except subprocess.TimeoutExpired:
            results.append({"name": name, "status": "fail", "seconds": 900.0, "detail": "timeout"})
            print(f"[fail] {name} (timeout)")
            if args.stop_on_fail:
                break

    total = round(time.time() - started_all, 1)
    summary = {
        "base": args.base,
        "totalSeconds": total,
        "counts": {status: sum(1 for row in results if row["status"] == status) for status in ("pass", "fail", "skipped")},
        "results": results,
    }
    if args.out:
        output = Path(args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"counts": summary["counts"], "totalSeconds": total}, ensure_ascii=False))
    return 0 if summary["counts"]["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
