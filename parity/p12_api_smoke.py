#!/usr/bin/env python3
"""P12 smoke: pipeline review, MCP/Skill CRUD, RPA request and home queue.

No model calls, so this smoke is fast and safe for CI.
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

import httpx


def load_env(path: str) -> dict:
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()
    env = load_env(args.env)
    base = args.base.rstrip("/")
    headers = {"Origin": base, "Sec-Fetch-Site": "same-origin"}
    review_target = f"smoke_{uuid.uuid4().hex[:10]}"
    task_id = None
    mcp_id = None
    skill_id = None

    try:
        with httpx.Client(base_url=base, timeout=30, headers=headers) as client:
            login = client.post(
                "/api/session",
                json={"email": env.get("ADMIN_EMAIL"), "password": env.get("ADMIN_PASSWORD")},
            )
            check(login.status_code == 200, f"login {login.status_code}")

            workbench = client.get("/api/workbench")
            check(workbench.status_code == 200, "workbench")
            check(isinstance(workbench.json().get("pipeline"), list), "pipeline queue present")

            decision = client.post(
                "/api/review-decisions",
                json={
                    "targetType": "script",
                    "targetId": review_target,
                    "stage": "p12_smoke",
                    "verdict": "pass",
                    "reason": "P12 smoke reason",
                },
            )
            check(decision.status_code in (200, 201), f"review decision {decision.status_code}")
            listing = client.get(
                "/api/review-decisions",
                params={"targetType": "script", "targetId": review_target, "limit": 5},
            )
            check(listing.status_code == 200, "review decision list")
            check(
                any(item.get("reason") == "P12 smoke reason" for item in listing.json().get("decisions", [])),
                "review decision stored",
            )

            mcp = client.post(
                "/api/mcp-servers",
                json={"name": "P12 MCP", "url": "https://example.com/mcp", "note": "smoke", "enabled": False},
            )
            check(mcp.status_code in (200, 201), f"mcp create {mcp.status_code}")
            mcp_id = mcp.json()["server"]["id"]
            patched = client.patch(f"/api/mcp-servers/{mcp_id}", json={"name": "P12 MCP 2"})
            check(patched.status_code == 200, f"mcp patch {patched.status_code}")

            skill = client.post(
                "/api/skills",
                json={"name": "P12 Skill", "description": "smoke", "prompt": "smoke prompt", "enabled": False},
            )
            check(skill.status_code in (200, 201), f"skill create {skill.status_code}")
            skill_body = skill.json()["skill"]
            skill_id = skill_body["id"]
            patched = client.patch(
                f"/api/skills/{skill_id}",
                json={
                    "name": "P12 Skill 2",
                    "description": "smoke",
                    "prompt": "smoke prompt 2",
                    "enabled": False,
                    "expectedRevision": skill_body["revision"],
                },
            )
            check(patched.status_code == 200, f"skill patch {patched.status_code}")

            task = client.post(
                "/api/product-tasks",
                json={
                    "productName": "P12 RPA 冒烟",
                    "productUrl": "https://example.com/p12",
                    "specification": "smoke",
                    "creators": ["冒烟达人"],
                    "scriptCount": 1,
                    "candidateTarget": 1,
                    "brief": "p12 smoke",
                },
            )
            check(task.status_code in (200, 201), f"task create {task.status_code}")
            task_id = task.json()["task"]["id"]
            rpa = client.post(
                f"/api/product-tasks/{task_id}/rpa-start", json={"stage": "selling_points"}
            )
            check(rpa.status_code == 200, f"rpa start {rpa.status_code}: {rpa.text[:200]}")
            check(rpa.json().get("request") is not None, "rpa request created")
    finally:
        try:
            with httpx.Client(base_url=base, timeout=30, headers=headers) as client:
                if mcp_id:
                    client.delete(f"/api/mcp-servers/{mcp_id}")
                if skill_id:
                    client.delete(f"/api/skills/{skill_id}")
        except Exception:
            pass
        try:
            import psycopg

            dsn = env["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
            with psycopg.connect(dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM review_decisions WHERE target_id = %s", (review_target,))
                    if task_id:
                        cur.execute("DELETE FROM app_meta WHERE key IN (%s, %s)", (f"rpa_request:{task_id}", f"collection:{task_id}"))
                        cur.execute("DELETE FROM product_tasks WHERE id = %s", (task_id,))
                conn.commit()
        except Exception as error:  # noqa: BLE001 - cleanup is best-effort
            print(f"cleanup warning: {error}", file=sys.stderr)

    print("p12 api smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
