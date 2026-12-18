#!/usr/bin/env python3
"""Model settings smoke: listing, saving, validation, and permissions."""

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
    employee_email = f"model_{run}@example.com"
    employee_pass = f"model-pass-{run}"
    try:
        with httpx.Client(base_url=args.base, timeout=30) as admin:
            check(admin.post("/api/session", json={"email": args.email, "password": args.password}, headers=origin).status_code == 200, "admin login")
            before = admin.get("/api/model-settings")
            check(before.status_code == 200, f"get settings {before.status_code}")
            data = before.json()
            if not data["available"]["online"]:
                print("model settings smoke: skipped (ollama offline)")
                return 0
            names = [item["name"] for item in data["available"]["models"]]
            check(bool(names), "models listed")
            check(bool(data["current"]), "current model")
            check(bool(data["embedModel"]), "embed model reported")
            original = data["current"]
            original_source = data["source"]
            target = next((name for name in names if name != original), original)

            saved = admin.put("/api/model-settings", json={"model": target}, headers=origin)
            check(saved.status_code == 200, f"save model {saved.status_code} {saved.text}")
            after = admin.get("/api/model-settings").json()
            check(after["current"] == target and after["source"] == "db", "db override")

            bad = admin.put("/api/model-settings", json={"model": "definitely-not-installed"}, headers=origin)
            check(bad.status_code == 400, f"unknown model rejected {bad.status_code}")
            check(admin.get("/api/model-settings").json()["current"] == target, "rejected model not saved")

            created = admin.post(
                "/api/users",
                json={"email": employee_email, "name": "Model Smoke", "password": employee_pass, "roles": ["employee"]},
                headers=origin,
            )
            check(created.status_code in (200, 201), f"create employee {created.status_code}")
            with httpx.Client(base_url=args.base, timeout=30) as employee:
                check(employee.post("/api/session", json={"email": employee_email, "password": employee_pass}, headers=origin).status_code == 200, "employee login")
                check(employee.get("/api/model-settings").status_code == 403, "employee forbidden")

            if original_source == "env":
                reset = admin.delete("/api/model-settings", headers=origin)
                check(reset.status_code == 200, f"reset settings {reset.status_code}")
                check(admin.get("/api/model-settings").json()["source"] == "env", "reset to env")
            else:
                check(admin.put("/api/model-settings", json={"model": original}, headers=origin).status_code == 200, "restore original")
    finally:
        cleanup(args.base, origin, args.email, args.password, [employee_email])

    print("model settings smoke: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
