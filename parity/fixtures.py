"""Shared product-task fixtures for smoke tests."""

from datetime import datetime, timedelta, timezone


def _today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def _shift(day: str, days: int) -> str:
    return (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=days)).date().isoformat()


def valid_buyin(product_url: str, product_id: str = "fixture_product", category: str = "面霜") -> dict:
    observed = _today()
    top10 = [
        {
            "rank": index + 1,
            "videoId": str(500 + index),
            "url": f"https://www.douyin.com/video/{500 + index}",
            "creator": f"来源达人{index + 1}",
            "productId": product_id,
        }
        for index in range(10)
    ]
    transcripts = {
        "501": "开场先说痛点，再说面霜的质地。",
        "502": "我用了一个月，脸确实没那么干了。",
        "503": "上脸不油，吸收很快。",
    }
    analyzed = [
        {
            "videoId": video_id,
            "transcript": text,
            "transcriptEvidenceUrl": "https://example.com/transcript",
            "durationSeconds": 60,
            "reviewNote": "已核听核看",
        }
        for video_id, text in transcripts.items()
    ]
    points = [
        {
            "id": "fixture_main",
            "kind": "main",
            "name": "保湿不干",
            "searchTerm": "面霜 保湿",
            "rationale": "两条原片都强调保湿",
            "quotes": [
                {"videoId": "501", "text": "开场先说痛点", "startSeconds": 0, "endSeconds": 4, "visual": "痛点画面", "context": "开场"},
                {"videoId": "502", "text": "脸确实没那么干了", "startSeconds": 5, "endSeconds": 9, "visual": "使用感受", "context": "使用感受"},
            ],
        },
        {
            "id": "fixture_support_1",
            "kind": "support",
            "name": "质地",
            "searchTerm": "面霜 质地",
            "rationale": "质地决定上脸感受",
            "quotes": [
                {"videoId": "501", "text": "面霜的质地", "startSeconds": 3, "endSeconds": 6, "visual": "质特写", "context": "产品介绍"}
            ],
        },
        {
            "id": "fixture_support_2",
            "kind": "support",
            "name": "吸收快",
            "searchTerm": "面霜 吸收",
            "rationale": "快速吸收是常见顾虑",
            "quotes": [
                {"videoId": "503", "text": "吸收很快", "startSeconds": 8, "endSeconds": 11, "visual": "吸收画面", "context": "上脸感受"}
            ],
        },
    ]
    return {
        "productUrl": product_url,
        "productId": product_id,
        "category": category,
        "observedOn": observed,
        "window": {
            "from": _shift(observed, 29),
            "to": observed,
            "days": 30,
            "metric": "settlement_amount",
            "order": "desc",
            "evidenceUrl": "https://example.com/buyin",
        },
        "top10": top10,
        "analyzed": analyzed,
        "points": points,
        "transitionNotes": "先讲痛点，再用使用感受证明。",
    }
