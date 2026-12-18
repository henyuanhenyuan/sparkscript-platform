"""Selected benchmark helpers shared by research generation and creator profiles."""
import re

from app.core.errors import ApiError

SEGMENTS = ("opening", "point-1", "point-2", "point-3", "closing")
LABELS = ("开头", "塑品卖点1", "塑品卖点2", "塑品卖点3", "结尾")
SENTENCE = re.compile(r"[^。！？!?\n]+(?:[。！？!?]+[”’」』）)]*|(?=\n|$))")


def suggest_quotes(video):
    transcript = video.get("transcript") or ""
    if not transcript.strip():
        return {}
    sentences = [match.group().strip() for match in SENTENCE.finditer(transcript) if match.group().strip()]
    if len(sentences) < 2:
        return {}
    return {"suggestedOpening": sentences[0], "suggestedClosing": sentences[-1]}


def accepted_benchmark_ids(task):
    rejected = {entry["videoId"] for entry in task.get("rejectedBenchmarks") or []}
    return [vid for vid in task["acceptedIds"] if vid not in rejected]


def generation_benchmark_ids(task):
    accepted = accepted_benchmark_ids(task)
    chosen = task.get("generationBenchmarkIds")
    return accepted if chosen is None else [vid for vid in accepted if vid in chosen]


def selected_benchmarks(task):
    ids = generation_benchmark_ids(task)
    by_id = {v["id"]: v for v in task["benchmarks"]}
    if any(vid not in by_id for vid in ids):
        raise ApiError(409, "对标队列发生变化，请重新筛选。")
    return [by_id[vid] for vid in ids]
