#!/usr/bin/env python3
"""Role smoke: builtin roles, boss protection, and password policy."""

import argparse
import os
import secrets
import sys
import time
from pathlib import Path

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


def cleanup(base: str, origin: dict, admin_email: str, admin_password: str, targets: list[str]) -> None:
    try:
        with httpx.Client(base_url=base, timeout=30) as admin:
            if admin.post("/api/session", json={"email": admin_email, "password": admin_password}, headers=origin).status_code != 200:
                return
            users = admin.get("/api/users").json().get("users", [])
            for target in targets:
                user = next((item for item in users if item["email"].lower() == target.lower()), None)
                if user:
                    admin.delete(f"/api/users/{user['id']}", headers=origin)
    except Exception:
        pass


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
    leader_email = f"leader_{run}@example.com"
    leader_pass = f"leader-pass-{run}"
    leader2_email = f"leader2_{run}@example.com"
    leader2_pass = f"leader2-pass-{run}"
    employee_email = f"employee_{run}@example.com"
    employee_pass = f"employee-pass-{run}"
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")

            roles = admin.get("/api/roles").json()["roles"]
            names = {role["name"]: role for role in roles}
            check(set(names) == {"boss", "root", "employee"}, "three fixed roles exist")
            for code in ("user.manage", "role.read", "knowledge.manage", "audit.read", "script.create"):
                check(code in names["root"]["permissions"], f"admin has {code}")

            check(
                admin.post(
                    "/api/users",
                    json={"email": f"multi_{run}@example.com", "name": "Multi", "password": "multi-pass-12345", "roles": ["employee", "root"]},
                    headers=origin,
                ).status_code == 400,
                "single role only",
            )
            created = admin.post(
                "/api/users",
                json={"email": leader_email, "name": "Leader Smoke", "password": leader_pass, "roles": ["root"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create leader {created.status_code} {created.text}")
            created_leader2 = admin.post(
                "/api/users",
                json={"email": leader2_email, "name": "Leader Two", "password": leader2_pass, "roles": ["root"]},
                headers=origin,
            )
            check(created_leader2.status_code in (200, 201), f"create second leader {created_leader2.status_code}")
            leader2_id = created_leader2.json()["user"]["id"]

            with httpx.Client(base_url=args.base, timeout=30) as leader:
                check(leader.post("/api/session", json={"email": leader_email, "password": leader_pass}, headers=origin).status_code == 200, "leader login")
                check(leader.get("/api/users").status_code == 200, "leader can list users")
                leader_list = leader.get("/api/users").json()["users"]
                leader_emails = {u["email"] for u in leader_list}
                check(args.email in leader_emails, "root can see protected boss")
                check(leader2_email in leader_emails, "root can see peer accounts")
                check(
                    leader.patch(f"/api/users/{leader2_id}", json={"name": "Cross Edit"}, headers=origin).status_code == 200,
                    "root can edit another root",
                )
                check(
                    leader.delete(f"/api/users/{leader2_id}", headers=origin).status_code == 200,
                    "root can delete another root",
                )

                owner_id = next(u["id"] for u in admin.get("/api/users").json()["users"] if u["email"] == args.email)
                check(leader.patch(f"/api/users/{owner_id}", json={"name": "Hijack"}, headers=origin).status_code == 403, "leader cannot edit boss")
                check(leader.delete(f"/api/users/{owner_id}", headers=origin).status_code == 403, "leader cannot delete boss")
                check(
                    leader.patch(f"/api/users/{owner_id}", json={"password": "hijack-pass-123"}, headers=origin).status_code == 403,
                    "leader cannot reset boss password",
                )
                check(
                    leader.post(
                        "/api/users",
                        json={"email": f"evil_{run}@example.com", "name": "Evil", "password": "evil-pass-12345", "roles": ["boss"]},
                        headers=origin,
                    ).status_code == 403,
                    "leader cannot create boss",
                )

                created_employee = leader.post(
                    "/api/users",
                    json={"email": employee_email, "name": "Employee Smoke", "password": employee_pass, "roles": ["employee"]},
                    headers=origin,
                )
                check(created_employee.status_code in (200, 201), f"leader creates employee {created_employee.status_code}")
                employee_id = created_employee.json()["user"]["id"]
                check(
                    leader.patch(f"/api/users/{employee_id}", json={"roles": ["boss"]}, headers=origin).status_code == 403,
                    "leader cannot grant boss",
                )
                check(
                    leader.patch(f"/api/users/{employee_id}", json={"roles": ["root"]}, headers=origin).status_code == 200,
                    "root can promote employee to root",
                )
                check(
                    leader.post(
                        "/api/users",
                        json={"email": f"promoted_{run}@example.com", "name": "Promoted", "password": "promoted-pass-123", "roles": ["root"]},
                        headers=origin,
                    ).status_code in (200, 201),
                    "root can create another root",
                )
                check(
                    leader.patch(f"/api/users/{employee_id}", json={"is_active": False}, headers=origin).status_code == 200,
                    "leader still manages employees",
                )

            check(
                admin.patch(f"/api/users/{employee_id}", json={"is_active": True, "roles": ["employee"]}, headers=origin).status_code == 200,
                "re-enable employee",
            )
            with httpx.Client(base_url=args.base, timeout=30) as employee:
                check(employee.post("/api/session", json={"email": employee_email, "password": employee_pass}, headers=origin).status_code == 200, "employee login")
                check(
                    employee.post(
                        "/api/session/password",
                        json={"currentPassword": employee_pass, "newPassword": "employee-new-12345"},
                        headers=origin,
                    ).status_code == 403,
                    "employee cannot change password",
                )
            with httpx.Client(base_url=args.base, timeout=30) as leader_two:
                check(leader_two.post("/api/session", json={"email": leader_email, "password": leader_pass}, headers=origin).status_code == 200, "leader login again")
                check(
                    leader_two.post(
                        "/api/session/password",
                        json={"currentPassword": leader_pass, "newPassword": "leader-new-pass-123"},
                        headers=origin,
                    ).status_code == 200,
                    "leader can change own password",
                )
    finally:
        cleanup(args.base, origin, args.email, args.password, [leader_email, leader2_email, employee_email, f"promoted_{run}@example.com"])

    print("role smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
