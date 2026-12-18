#!/usr/bin/env python3
"""Smoke: creator library and collection library CRUD, archives and uniqueness."""

import argparse
import asyncio
import os
import sys
from datetime import date

import asyncpg
import httpx


def load_env(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


async def cleanup(dsn: str, creator_id: str, collection_ids: list[str]) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute("DELETE FROM creators WHERE id = $1", creator_id)
        await conn.execute("DELETE FROM collections WHERE id = ANY($1::text[])", collection_ids)
    finally:
        await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--email", default="admin@local.test")
    parser.add_argument("--password", default="local-admin-password-2026")
    args = parser.parse_args()

    load_env(args.env)
    email = os.environ.get("ADMIN_EMAIL", args.email)
    password = os.environ.get("ADMIN_PASSWORD", args.password)
    dsn = os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")
    origin = {"Origin": args.base}
    suffix = str(os.getpid())
    creator_name = f"p11-creator-{suffix}"
    video_url = f"https://www.douyin.com/video/p11-{suffix}"
    creator_id = ""
    collection_ids: list[str] = []

    with httpx.Client(base_url=args.base, headers=origin, timeout=30) as client:
        response = client.post("/api/session", json={"email": email, "password": password})
        check(response.status_code == 200, f"login {response.status_code}")

        response = client.post(
            "/api/creators",
            json={"name": creator_name, "summary": "口播直接，痛点开场", "videoUrls": ["https://example.com/v1"]},
        )
        check(response.status_code == 201, f"create creator {response.status_code} {response.text[:160]}")
        creator = response.json()["creator"]
        creator_id = creator["id"]
        check(creator["revision"] == 1, "creator revision")

        listed = client.get("/api/creators", params={"status": "active", "q": creator_name})
        check(any(item["id"] == creator_id for item in listed.json()["creators"]), "creator listed")

        duplicate = client.post("/api/creators", json={"name": creator_name})
        check(duplicate.status_code == 409, f"duplicate creator {duplicate.status_code}")

        updated = client.patch(
            f"/api/creators/{creator_id}",
            json={"name": creator_name, "summary": "已更新人设", "expectedRevision": 1},
        )
        check(updated.status_code == 200 and updated.json()["creator"]["revision"] == 2, "creator update")

        stale = client.patch(
            f"/api/creators/{creator_id}",
            json={"name": creator_name, "summary": "旧版本", "expectedRevision": 1},
        )
        check(stale.status_code == 409, f"creator stale revision {stale.status_code}")

        video = client.post(
            "/api/collections",
            json={
                "kind": "video",
                "title": f"p11 video {suffix}",
                "sourceUrl": video_url,
                "publishedOn": date.today().isoformat(),
                "sellingPoints": ["保湿"],
                "transcript": "原始话术",
                "shoppingCart": True,
            },
        )
        check(video.status_code == 201, f"create video {video.status_code} {video.text[:160]}")
        video_id = video.json()["collection"]["id"]
        collection_ids.append(video_id)

        duplicate_video = client.post(
            "/api/collections",
            json={"kind": "video", "title": "dup", "sourceUrl": video_url, "publishedOn": date.today().isoformat()},
        )
        check(duplicate_video.status_code == 409, f"duplicate video {duplicate_video.status_code}")

        phrase = client.post(
            "/api/collections",
            json={"kind": "phrase", "title": f"p11 phrase {suffix}", "transcript": "你是不是也这样"},
        )
        check(phrase.status_code == 201, f"create phrase {phrase.status_code}")
        collection_ids.append(phrase.json()["collection"]["id"])

        archived = client.patch(
            f"/api/collections/{video_id}",
            json={
                "kind": "video",
                "title": f"p11 video {suffix}",
                "sourceUrl": video_url,
                "publishedOn": date.today().isoformat(),
                "status": "archived",
                "expectedRevision": 1,
            },
        )
        check(archived.status_code == 200, f"archive video {archived.status_code} {archived.text[:160]}")
        check(archived.json()["collection"]["status"] == "archived", "archive status")

        counts = client.get("/api/collections", params={"status": "active"}).json()["counts"]
        check(isinstance(counts.get("video"), int) and isinstance(counts.get("phrase"), int), "collection counts")

    asyncio.run(cleanup(dsn, creator_id, collection_ids))
    print("p11 libraries smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
