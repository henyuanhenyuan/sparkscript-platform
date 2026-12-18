"""Revisit older Bilibili search hits that entered a batch before platform dates were checked."""
from app.core.research.evidence import on_domain, publication_day, rejected_benchmark_ids, video_key


def undated_search_hit(row):
    url = row.get("url")
    return not row.get("publishedAt") and bool(url) and on_domain(url, "bilibili.com") and bool(row.get("searchUrl"))


def revisit(task):
    accepted = set(task.get("acceptedIds") or [])
    moved, kept = [], []
    for row in task.get("benchmarks", []):
        edited = any(row.get(key) for key in ("manualImport", "quotesBy", "transcriptBy", "benchmarkCheck", "openingText", "closingText"))
        documented = any(card.get("source") == "authorized_report" for card in row.get("productCards", []))
        if undated_search_hit(row) and row["id"] not in accepted and not edited and not documented:
            moved.append(row)
        else:
            kept.append(row)
    if moved:
        task["benchmarks"] = kept
        task["batchPresented"] = False
    return moved


def retain_leads(task, moved, leads, window=None):
    selected = {row["id"] for row in task["benchmarks"]}
    excluded = rejected_benchmark_ids(task) | selected
    historical = task.get("sourceReports", {}).get("benchmarks", {}).get("leads", [])
    records = {video_key(row["url"]):row for row in historical if undated_search_hit(row)}
    for row in [*moved, *leads]:
        records[video_key(row["url"])] = row
    kept = []
    for key, row in records.items():
        if key in excluded:
            continue
        if window and row.get("publishedAt"):
            try:
                if not window["start"] <= publication_day(row["publishedAt"]) <= window["end"]:
                    continue
            except (TypeError, ValueError):
                continue
        kept.append(row)
    return kept[:400]