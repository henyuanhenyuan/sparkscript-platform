"""Use the product's own verified videos as writing references when search is unavailable."""
from app.core.research.rankings import analysis_videos


def create_self_benchmarks(task: dict) -> int:
    """Load the product's own transcribed rows into the benchmark slot.

    These are explicitly marked self references, not external comparable works.
    They preserve script generation without pretending to be a third-party search.
    """
    rows = [row for row in analysis_videos(task) if str(row.get("transcript") or "").strip()]
    if not rows:
        return 0
    labels = [str(point.get("label") or "").strip()
              for point in task.get("points") or [] if str(point.get("label") or "").strip()]
    existing = {str(row.get("id")) for row in task.get("benchmarks") or []}
    created = []
    for row in rows[:max(1, int(task.get("candidateCount") or 10))]:
        benchmark_id = "self_" + str(row.get("id") or "")
        if benchmark_id in existing:
            continue
        reason = "本商品自己的百应原视频，仅用于写作结构和口播语气参考"
        created.append({
            "id": benchmark_id,
            "url": row.get("url") or row.get("sourceUrl"),
            "title": row.get("title") or str(row.get("description") or "")[:300],
            "description": row.get("description"),
            "author": row.get("author"),
            "publishedAt": row.get("publishedAt"),
            "transcript": row.get("transcript"),
            "commerce": True,
            "sameCategory": True,
            "sameSellingPoint": True,
            "matchedSellingPoints": labels[:5],
            "matchReason": reason,
            "similarityEvidence": reason,
            "selfReference": True,
            "source": "self_reference",
            "productUrl": row.get("productUrl"),
            "sourceUrl": row.get("sourceUrl"),
            "productCards": row.get("productCards") or [],
        })
    if not created:
        return 0
    task["benchmarks"] = [*(task.get("benchmarks") or []), *created][:max(1, int(task.get("candidateCount") or 10))]
    task["batchPresented"] = True
    task["selfReferenceBenchmarks"] = True
    return len(created)
