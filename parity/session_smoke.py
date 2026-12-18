#!/usr/bin/env python3
"""Session smoke: listing, per-session revocation, and ownership boundaries."""

import argparse
import asyncio
import hashlib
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


def dsn() -> str:
    return os.environ["DATABASE_URL"].replace("postgresql+asyncpg", "postgresql")


async def plant_expired(email: str, session_id: str) -> None:
    conn = await asyncpg.connect(dsn())
    try:
        user_id = await conn.fetchval("SELECT id FROM users WHERE lower(email) = lower($1)", email)
        await conn.execute(
            "INSERT INTO sessions (id, user_id, expires_at) VALUES ($1, $2, now() - interval '1 day')",
            session_id,
            user_id,
        )
    finally:
        await conn.close()


async def cleanup(email: str) -> None:
    conn = await asyncpg.connect(dsn())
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
    member_email = f"sess_{run}@example.com"
    owner_email = ""
    original = f"session-pass-{run}"
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            created = admin.post(
                "/api/users",
                json={"email": member_email, "name": "Session Smoke", "password": original, "roles": ["root"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create user {created.status_code}")

            with httpx.Client(base_url=args.base, timeout=30) as first, httpx.Client(base_url=args.base, timeout=30) as second:
                check(first.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "first login")
                check(second.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "second login")

                sessions = first.get("/api/sessions").json()["sessions"]
                check(len(sessions) == 2, f"two sessions {sessions}")
                check(sum(1 for item in sessions if item["current"]) == 1, "exactly one current")
                check(
                    all(len(item["id"]) == 12 and all(c in "0123456789abcdef" for c in item["id"]) for item in sessions),
                    "fingerprints",
                )

                other = next(item for item in sessions if not item["current"])
                revoked = first.post("/api/sessions/revoke", json={"sessionId": other["id"]}, headers=origin)
                check(revoked.status_code == 200 and revoked.json()["revoked"] == 1, "revoke one")
                check(second.get("/api/session").json()["authenticated"] is False, "second revoked")
                check(first.get("/api/session").json()["authenticated"] is True, "first kept")

                mine = next(item for item in first.get("/api/sessions").json()["sessions"] if item["current"])
                check(
                    first.post("/api/sessions/revoke", json={"sessionId": mine["id"]}, headers=origin).status_code == 409,
                    "cannot revoke current",
                )

                admin_session = admin.get("/api/sessions").json()["sessions"][0]
                member_ids = {item["id"] for item in first.get("/api/sessions").json()["sessions"]}
                check(admin_session["id"] not in member_ids, "no cross-user listing")
                check(
                    first.post("/api/sessions/revoke", json={"sessionId": admin_session["id"]}, headers=origin).status_code == 404,
                    "cannot revoke others",
                )
                check(admin.get("/api/session").json()["authenticated"] is True, "admin kept")

                with httpx.Client(base_url=args.base, timeout=30) as third:
                    check(third.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "third login")
                    others = first.post("/api/sessions/revoke", json={"scope": "others"}, headers=origin)
                    check(others.status_code == 200 and others.json()["revoked"] >= 1, "revoke others")
                    check(third.get("/api/session").json()["authenticated"] is False, "third revoked")
                    check(first.get("/api/session").json()["authenticated"] is True, "first still valid")

                expired_id = hashlib.sha256(f"expired-{member_email}".encode()).hexdigest()
                asyncio.run(plant_expired(member_email, expired_id))
                listed = {item["id"] for item in first.get("/api/sessions").json()["sessions"]}
                check(expired_id[:12] not in listed, "expired hidden")

                with httpx.Client(base_url=args.base, timeout=30) as fourth, httpx.Client(base_url=args.base, timeout=30) as fifth:
                    check(fourth.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "fourth login")
                    check(fifth.post("/api/session", json={"email": member_email, "password": original}, headers=origin).status_code == 200, "fifth login")
                    user_id = next(u["id"] for u in admin.get("/api/users").json()["users"] if u["email"] == member_email)
                    new_pass = f"reset-pass-{run}"
                    check(admin.patch(f"/api/users/{user_id}", json={"password": new_pass}, headers=origin).status_code == 200, "admin reset")
                    check(fourth.get("/api/session").json()["authenticated"] is False, "fourth revoked by reset")
                    check(fifth.get("/api/session").json()["authenticated"] is False, "fifth revoked by reset")
                    with httpx.Client(base_url=args.base, timeout=30) as relogin:
                        check(relogin.post("/api/session", json={"email": member_email, "password": new_pass}, headers=origin).status_code == 200, "reset password works")

                owner_email = f"owner_{run}@example.com"
                owner_pass = f"owner-pass-{run}"
                owner_new = f"owner-new-{run}"
                created_owner = admin.post(
                    "/api/users",
                    json={"email": owner_email, "name": "Owner Smoke", "password": owner_pass, "roles": ["boss"]},
                    headers=origin,
                )
                check(created_owner.status_code in (200, 201), "create owner")
                with httpx.Client(base_url=args.base, timeout=30) as owner:
                    check(owner.post("/api/session", json={"email": owner_email, "password": owner_pass}, headers=origin).status_code == 200, "owner login")
                    owner_id = next(u["id"] for u in owner.get("/api/users").json()["users"] if u["email"] == owner_email)
                    check(owner.patch(f"/api/users/{owner_id}", json={"password": owner_new}, headers=origin).status_code == 200, "self reset")
                    check(owner.get("/api/session").json()["authenticated"] is True, "self reset keeps current session")
                with httpx.Client(base_url=args.base, timeout=30) as owner_relogin:
                    check(owner_relogin.post("/api/session", json={"email": owner_email, "password": owner_new}, headers=origin).status_code == 200, "self reset password works")
    finally:
        asyncio.run(cleanup(member_email))
        asyncio.run(cleanup(owner_email))

    print("session smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
