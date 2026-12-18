"""JSON source bridge. Metadata writes each verified row as a complete UTF-8 JSON line."""
import json
import sys

from buyin import ReportUnavailable, read_report
from video_metadata import read_metadata

if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    mode = sys.argv[1]

    def emit(record):
        print(json.dumps(record, ensure_ascii=False, separators=(",", ":")), flush=True)

    try:
        task = json.load(sys.stdin)
        if not isinstance(task, dict):
            raise ValueError("invalid task payload")
        if mode == "buyin-status":
            from buyin_profile import profile
            from buyin_browser import browser_available
            result = profile().capabilities(task.get("productId"))
            result["hasBrowser"]=browser_available()
            result["ready"]=result["ready"] and result["hasBrowser"]
        elif mode == "metadata":
            read_metadata(task, on_row=lambda row: emit({"row": row}))
            result = {"complete": True}
        elif mode == "benchrank":
            from benchmark_candidates import rank
            result = rank(task)
        elif mode == "classify":
            from media_classifier import classify_media
            media_url = task.get("mediaUrl") if isinstance(task.get("mediaUrl"), str) else ""
            result = {"format": classify_media(media_url, width=task.get("width", 0),
                                               height=task.get("height", 0), duration=task.get("duration", 0)) or ""}
        elif mode == "productterms":
            from web_search import product_terms
            title = task.get("title") if isinstance(task.get("title"), str) else ""
            result = {"keyword": product_terms(title) if title else ""}
        elif mode == "websearch":
            from web_search import search
            search(task, on_hit=lambda hit: emit({"hit":hit}), on_warning=lambda note: emit({"warning":note}),
                   on_search=lambda receipt: emit({"search":receipt}),on_success=lambda: emit({"searchSucceeded":True}))
            result = {"complete": True}
        else:
            result = {"buyin": read_report}[mode](task)
    except ReportUnavailable as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "读取平台数据失败，请检查数据源配置和授权状态。"}
    emit(result)
