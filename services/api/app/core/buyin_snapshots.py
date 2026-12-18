"""Task-scoped official GMV observations captured while a non-replayable filter is visible."""
import hashlib
import json
import re
from datetime import date, datetime, timezone

from app.core import buyin_setup_store as store
from app.core import buyin_official_rows as originals
from app.core.errors import ApiError
from app.core.research.rankings import batch_metric, official_empty_gmv


def task_folder(root, task_id):
    return root / "snapshots" / hashlib.sha256(task_id.encode()).hexdigest()


def publish_snapshot(root, state, binding):
    run_id = state["runId"]
    sku = state.get("sku")
    rows = binding.get("rows") or []
    if (not re.fullmatch(r"[a-f0-9]{32}", run_id) or not sku or binding.get("productId") != sku
            or not binding.get("reportUrl")
            or len(rows) > 10 or not rows and not official_empty_gmv(binding)):
        return None
    try:
        metric=batch_metric(binding)
    except ApiError:
        return None
    evidence={}
    if binding.get("evidenceType")==originals.KIND:
        try:
            key,rows=originals.read_capture(binding,sku)
        except (KeyError,TypeError,ValueError):
            return None
        evidence={"evidenceType":originals.KIND,"sourceSnapshotId":key,"capturedAt":binding["observedAt"],
                  "partial":binding.get("partial",False),"availableRows":len(rows),
                  **({"sourceExhausted":True} if binding.get("partial") else {}),
                  "missingWorkLinks":sum(not row["url"] for row in rows)}
    else:
        coverage = binding.get("rankingCoverage") or {}
        if (len(rows) != 10 and (metric != "gmv" or coverage.get("scope") not in {"official", "partial"})
                or any(not row.get("url") for row in rows) or len({row["url"] for row in rows}) != len(rows)):
            return None
        if coverage:
            evidence = {"rankingCoverage":coverage, "partial":coverage.get("scope") == "partial",
                        "availableRows":len(rows)}
    period = {k:binding[k] for k in ("periodStart","periodEnd","observedOn","periodLabel") if binding.get(k)}
    if period.get("periodStart") and period.get("periodEnd"):
        try:
            if date.fromisoformat(period["periodStart"])>date.fromisoformat(period["periodEnd"]):
                return None
        except (TypeError, ValueError):
            return None
    elif metric!="settlement" or period.get("periodLabel")!="近30天" or not period.get("observedOn"):
        return None
    if any(any(row.get(k)!=v for k,v in period.items()) for row in rows):
        return None
    folder = task_folder(root, state["taskId"])
    if evidence.get("evidenceType") == originals.KIND:
        previous=store.get(folder/"current-settlement.json")
        if isinstance(previous, dict) and previous.get("evidenceType")==originals.KIND:
            if previous.get("sourceSnapshotId")==key:
                try:
                    prev_doc = store.get(folder/(previous["id"]+".json"))
                    originals.reconcile_links(prev_doc["rows"],rows)
                except (ApiError,ValueError,KeyError,TypeError):
                    return None
                evidence["missingWorkLinks"]=sum(not row["url"] for row in rows)
            elif previous.get("capturedAt"):
                try:
                    if datetime.fromisoformat(previous["capturedAt"])>=datetime.fromisoformat(evidence["capturedAt"]):
                        return None
                except (TypeError, ValueError):
                    pass
    metadata = {"id":run_id, "taskId":state["taskId"], "productId":sku, "rankingMetric":metric, **period,**evidence,
                "observedAt":datetime.now(timezone.utc).isoformat(),
                "missingDescriptions":sum(not (r.get("description") or "").strip() for r in rows)}
    store.private_dir(folder)
    store.put(folder / (run_id + ".json"), json.dumps({"sourceUrl":binding["reportUrl"],"rows":rows},ensure_ascii=False))
    store.put(folder / ("current-settlement.json" if metric=="settlement" else "current.json"), json.dumps(metadata,ensure_ascii=False))
    return metadata


def pending_snapshot(task, sku, root=None, metric=None):
    if not task or not task.get("id") or not sku:
        return None
    folder = task_folder(root or store.directory(), task["id"])
    if metric is None:
        return pending_snapshot(task,sku,root,"settlement") or pending_snapshot(task,sku,root,"gmv")
    pointer = folder / ("current-settlement.json" if metric=="settlement" else "current.json")
    try:
        if not pointer.is_file() or pointer.stat().st_size > 4096:
            return None
        metadata = store.get(pointer)
        if not isinstance(metadata, dict):
            return None
        observed = datetime.fromisoformat(metadata["observedAt"])
        relative = (metric=="settlement" and metadata.get("periodLabel")=="近30天" and metadata.get("observedOn")
                    and not metadata.get("periodStart") and not metadata.get("periodEnd"))
        if (observed.tzinfo is None or not relative and date.fromisoformat(metadata["periodStart"]) > date.fromisoformat(metadata["periodEnd"])
                or type(metadata["missingDescriptions"]) is not int or not 0 <= metadata["missingDescriptions"] <= 10):
            return None
    except (KeyError, TypeError, ValueError, OSError):
        return None
    if (metadata.get("productId") != sku or metadata.get("taskId") != task["id"]
            or not re.fullmatch(r"[a-f0-9]{32}", str(metadata.get("id","")))
            or not (folder / (metadata["id"] + ".json")).is_file()):
        return None
    buyin=(task.get("sourceReports") or {}).get("buyin") or {}
    receipt = (buyin.get("rankings") or {}).get(metric,{}) if "rankings" in buyin else (buyin if metric=="gmv" else {})
    if metadata["id"] == receipt.get("lastSnapshotId"):
        return None
    try:
        accepted = receipt.get("acceptedAt")
        if accepted and datetime.fromisoformat(accepted) >= observed:
            return None
    except (TypeError, ValueError):
        pass
    return {**metadata,"rankingMetric":metric}


def snapshot_rows(task_id, metadata):
    folder = task_folder(store.directory(), task_id)
    return store.get(folder / (metadata["id"] + ".json"))