#!/usr/bin/env python3
"""Self-service password smoke: validation, session revocation, and login."""

import argparse
import asyncio
import os
import secrets
import sys
import time
from pathlib import Path

import asyncpg
import httpx


def load_env(path: str) -> None:
    file = Path(path)
    if not file.exists():
        return
    for line in file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")


async def cleanup(email: str) -> None:
    conn = await asyncpg.connect(os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql"))
    try:
        user_id = await conn.fetchval("SELECT id FROM users WHERE lower(email) = lower($1)", email)
        if not user_id:
            return
        await conn.execute("DELETE FROM sessions WHERE user_id = $1", user_id)
        await conn.execute("DELETE FROM casbin_rule WHERE v0 = $1", f"user:{user_id}")
        await conn.execute("DELETE FROM auth_events WHERE user_id = $1", user_id)
        await conn.execute("DELETE FROM users WHERE id = $1", user_id)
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
    origin = {"Origin": args.base}

    for _ in range(40):
        try:
            if httpx.get(args.base + "/healthz", timeout=1).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("FAIL: server not ready")

    run = secrets.token_hex(3)
    member_email = f"pwd_{run}@example.com"
    original = f"original-pass-{run}"
    changed = f"changed-pass-{run}"
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            created = admin.post(
                "/api/users",
                json={"email": member_email, "name": "Password Smoke", "password": original, "roles": ["root"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create user {created.status_code}")

            with httpx.Client(base_url=args.base, timeout=30) as first, httpx.Client(base_url=args.base, timeout=30) as second:
                check(first.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "first login")
                check(second.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "second login")

                body = {"currentPassword": "wrong-password", "newPassword": changed}
                check(first.post("/api/session/password", json=body, headers=origin).status_code == 400, "wrong current password")
                check(
                    first.post("/api/session/password", json={"currentPassword": original, "newPassword": "short"}, headers=origin).status_code == 400,
                    "short new password",
                )
                check(
                    first.post("/api/session/password", json={"currentPassword": original, "newPassword": original}, headers=origin).status_code == 400,
                    "same password",
                )
                changed_response = first.post("/api/session/password", json={"currentPassword": original, "newPassword": changed}, headers=origin)
                check(changed_response.status_code == 200, f"change password {changed_response.status_code} {changed_response.text}")

                check(first.get("/api/session").json().get("authenticated") is True, "current session kept")
                check(second.get("/api/session").json().get("authenticated") is False, "other session revoked")

            with httpx.Client(base_url=args.base, timeout=30) as relogin:
                check(relogin.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 401, "old password rejected")
                check(relogin.post("/api/session", json={"email": member_email, "password": changed}, headers=origin).status_code == 200, "new password works")
    finally:
        asyncio.run(cleanup(member_email))

    print("password smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
