#!/usr/bin/env python3
"""End-to-end RBAC smoke test against a running API."""

import argparse
import secrets
import sys

import httpx


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"FAIL: {message}")


def login(client: httpx.Client, email: str, password: str, origin: dict) -> httpx.Response:
    return client.post("/api/session", json={"email": email, "password": password}, headers=origin)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--email", required=True)
    parser.add_argument("--password", required=True)
    args = parser.parse_args()

    origin = {"Origin": args.base}
    suffix = secrets.token_hex(3)
    email = f"qa_{suffix}@example.com"
    password = "qa-password-2026"

    with httpx.Client(base_url=args.base, timeout=10) as admin:
        response = login(admin, args.email, args.password, origin)
        check(response.status_code == 200, f"admin login {response.status_code}")
        me = admin.get("/api/session").json()
        check(me.get("roles") == ["boss"], "expected a BOSS login")

        response = admin.post(
            "/api/roles",
            json={"name": f"custom_{suffix}", "permissions": ["script.read"]},
            headers=origin,
        )
        check(response.status_code == 405, "role templates are read-only")

        response = admin.post(
            "/api/users",
            json={"email": email, "name": "Smoke User", "password": password, "roles": ["employee"]},
            headers=origin,
        )
        check(response.status_code in (200, 201), f"create user {response.status_code}")
        user_id = response.json()["user"]["id"]

        try:
            with httpx.Client(base_url=args.base, timeout=10) as user:
                response = login(user, email, password, origin)
                check(response.status_code == 200, f"user login {response.status_code}")
                me = user.get("/api/session").json()
                check(me["roles"] == ["employee"], "expected employee role")
                expected = {"session.read", "task.read", "task.write", "task.judge",
                            "script.read", "script.create", "script.business_review", "knowledge.apply"}
                check(set(me["permissions"]) == expected, "unexpected employee permissions")
                check(me.get("isAdmin") is False, "user should not be admin")
                check(user.get("/api/users").status_code == 403, "user must not list users")
                check(user.get("/api/roles").status_code == 403, "user must not list roles")

            path = f"/api/users/{user_id}"
            check(admin.patch(path, json={"roles": []}, headers=origin).status_code == 400,
                  "accounts require one fixed role")
            check(admin.patch(path, json={"is_active": False}, headers=origin).status_code == 200,
                  "deactivate employee")
        finally:
            check(admin.delete(f"/api/users/{user_id}", headers=origin).status_code == 200,
                  "delete temporary account")

    print("rbac smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
