#!/usr/bin/env python3
"""Evaluate a local model against exported rewrite samples.

Uses the same prompts and scoped validation as the worker, then reports schema
validity, scoped compliance, employee-copy adherence, similarity to the
reference revision, and local audit results.

    python services/worker/python/evaluate_rewrite.py \
        --data var/lora/rewrite.jsonl --model qwen3:4b --out var/lora/eval.json
"""

import argparse
import difflib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mcn_worker as mw  # noqa: E402


def load_samples(path: Path, limit: int | None) -> list[dict]:
    samples = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        samples.append(json.loads(line))
        if limit and len(samples) >= limit:
            break
    return samples


def sample_state(sample: dict) -> tuple[dict, dict, dict]:
    system = json.loads(sample["messages"][0]["content"])
    request = json.loads(sample["messages"][1]["content"])
    reference = json.loads(sample["messages"][2]["content"])
    feedback_rows = [
        {
            "id": row["feedbackId"],
            "segmentId": row["segmentId"],
            "reason": row.get("reason", ""),
            "proposedText": row.get("proposedText", ""),
            "proposedVisual": row.get("proposedVisual", ""),
            "status": "submitted",
        }
        for row in request.get("feedback") or []
    ]
    item = {
        "bundle": {
            "script": {
                "id": sample["metadata"]["scriptId"],
                "version": sample["metadata"]["fromVersion"],
                "segments": request.get("segments") or [],
                "product": request.get("product", ""),
                "creator": request.get("creator", ""),
                "title": request.get("title", ""),
                "facts": request.get("facts"),
                "references": request.get("references") or [],
                "sentenceLocks": [],
            },
            "feedback": feedback_rows,
        },
        "feedbackIds": [row["id"] for row in feedback_rows],
        "tasks": [],
        "memories": system.get("memories") or [],
    }
    material = mw.build_material(item)
    state = {
        "scriptId": sample["metadata"]["scriptId"],
        "version": sample["metadata"]["fromVersion"],
        "feedbackIds": item["feedbackIds"],
        "feedback": feedback_rows,
        "originalSegments": request.get("segments") or [],
        "sentenceLocks": [],
        "material": material,
        "rules": system.get("rules"),
    }
    return state, reference, request


def compare(state: dict, segments: list[dict], reference: list[dict], request: dict) -> dict:
    original_index = {row["id"]: index for index, row in enumerate(state["originalSegments"])}
    reference_by_id = {row["id"]: row for row in reference}
    targets = {row["segmentId"] for row in state["feedback"]}
    exact = 0
    speech_hits = 0
    visual_hits = 0
    similarity: list[float] = []
    outputs: dict[str, dict] = {}
    employee_ok = True
    copy = mw._employee_copy(state["feedback"], state["originalSegments"])
    for row in segments:
        if row["id"] not in targets:
            continue
        index = original_index.get(row["id"], -1)
        # Imported history may renumber segment ids per version; fall back to position.
        ref = reference_by_id.get(row["id"]) or (reference[index] if 0 <= index < len(reference) else {})
        if row["speech"] == ref.get("speech"):
            speech_hits += 1
        if row["visual"] == ref.get("visual"):
            visual_hits += 1
        if row["speech"] == ref.get("speech") and row["visual"] == ref.get("visual"):
            exact += 1
        similarity.append(difflib.SequenceMatcher(None, row["speech"], str(ref.get("speech", ""))).ratio())
        outputs[row["id"]] = {"speech": row["speech"], "visual": row["visual"]}
        if row["id"] in copy and row["speech"] != copy[row["id"]]:
            employee_ok = False
    total = max(1, len(targets))
    return {
        "changedSegments": len(targets),
        "exactChanged": exact,
        "exactRate": round(exact / total, 4),
        "speechRate": round(speech_hits / total, 4),
        "visualRate": round(visual_hits / total, 4),
        "similarity": round(sum(similarity) / len(similarity), 4) if similarity else 0.0,
        "employeeCopy": employee_ok,
        "outputs": outputs,
    }


def evaluate(sample: dict, worker: "mw.Worker", audit: bool) -> dict:
    result: dict = {
        "scriptId": sample["metadata"]["scriptId"],
        "fromVersion": sample["metadata"]["fromVersion"],
        "toVersion": sample["metadata"]["toVersion"],
        "feedbackIds": sample["metadata"]["feedbackIds"],
    }
    try:
        state, reference, request = sample_state(sample)
    except Exception as error:
        return {**result, "valid": False, "error": f"sample: {error}"}
    try:
        segments, summary = worker.generate(state)
    except mw.WorkerError as error:
        return {**result, "valid": False, "error": f"{error.reason}: {error}"}
    except Exception as error:
        return {**result, "valid": False, "error": str(error)}
    if segments is None:
        return {**result, "valid": False, "error": f"blocked: {summary}"}

    result.update({"valid": True, "summary": summary})
    result.update(compare(state, segments, reference.get("segments") or [], request))
    if audit:
        try:
            state_with_segments = {**state, "segments": segments}
            value, _, _ = worker._audit_cached(state_with_segments)
            result["auditVerdict"] = value.get("verdict")
            result["auditSummary"] = value.get("summary")
        except mw.WorkerError as error:
            result["auditVerdict"] = "error"
            result["auditSummary"] = f"{error.reason}: {error}"
        except Exception as error:  # keep going; one bad sample should not abort the run
            result["auditVerdict"] = "error"
            result["auditSummary"] = str(error)
    return result


def summarize(results: list[dict]) -> dict:
    valid = [row for row in results if row.get("valid")]
    audited = [row for row in valid if row.get("auditVerdict") in ("pass", "needs_changes")]
    return {
        "samples": len(results),
        "valid": len(valid),
        "validRate": round(len(valid) / len(results), 4) if results else 0.0,
        "exactRate": round(sum(row["exactRate"] for row in valid) / len(valid), 4) if valid else 0.0,
        "speechRate": round(sum(row["speechRate"] for row in valid) / len(valid), 4) if valid else 0.0,
        "visualRate": round(sum(row["visualRate"] for row in valid) / len(valid), 4) if valid else 0.0,
        "similarity": round(sum(row["similarity"] for row in valid) / len(valid), 4) if valid else 0.0,
        "employeeCopyRate": round(sum(1 for row in valid if row.get("employeeCopy")) / len(valid), 4) if valid else 0.0,
        "auditPassRate": round(sum(1 for row in audited if row.get("auditVerdict") == "pass") / len(audited), 4) if audited else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", default=None)
    parser.add_argument("--ollama", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-audit", action="store_true")
    parser.add_argument("--runs-dir", default=None)
    args = parser.parse_args()

    data = Path(args.data)
    if not data.exists():
        raise SystemExit(f"dataset not found: {data}")
    samples = load_samples(data, args.limit)
    if not samples:
        raise SystemExit("dataset has no samples")
    runs_dir = Path(args.runs_dir) if args.runs_dir else Path(tempfile.mkdtemp(prefix="mcn-eval-"))
    worker = mw.Worker(
        mw.Config(
            site="http://127.0.0.1:8000",
            token="evaluation",
            provider="ollama",
            base_url=args.ollama.rstrip("/"),
            api_key="",
            model=args.model,
            once=True,
            timeout=300,
            audit_rounds=0,
            runs_dir=runs_dir,
            database_url=os.environ.get("DATABASE_URL", ""),
        )
    )

    results = []
    for index, sample in enumerate(samples, start=1):
        print(f"[{index}/{len(samples)}] {sample['metadata']['scriptId']} v{sample['metadata']['fromVersion']}->v{sample['metadata']['toVersion']}", file=sys.stderr)
        try:
            results.append(evaluate(sample, worker, not args.no_audit))
        except Exception:
            results.append({"scriptId": sample["metadata"]["scriptId"], "valid": False, "error": traceback.format_exc(limit=2)})

    report = {
        "model": args.model,
        "dataset": str(data),
        "audit": not args.no_audit,
        "summary": summarize(results),
        "results": results,
    }
    if args.out:
        output = Path(args.out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
