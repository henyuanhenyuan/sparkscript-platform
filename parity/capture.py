#!/usr/bin/env python3
"""Capture GET responses from a running workbench as a golden snapshot."""

import argparse
import json
import sys
from datetime import datetime, timezone

import httpx

DEFAULT_PATHS = [
    "/api/session",
    "/api/workbench",
    "/api/product-tasks",
    "/api/hooks",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--cookie", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--path", action="append", default=[])
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()

    paths = args.path or DEFAULT_PATHS
    responses: dict[str, object] = {}

    with httpx.Client(
        base_url=args.base.rstrip("/"),
        headers={"Cookie": args.cookie, "Accept": "application/json"},
        timeout=args.timeout,
        follow_redirects=False,
    ) as client:
        for path in paths:
            try:
                response = client.get(path)
                try:
                    body: object = response.json()
                except ValueError:
                    body = response.text
                responses[path] = {"status": response.status_code, "body": body}
            except httpx.HTTPError as error:
                responses[path] = {"error": str(error)}

    snapshot = {
        "capturedAt": datetime.now(timezone.utc).isoformat(),
        "base": args.base,
        "responses": responses,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, indent=2, sort_keys=True)

    print(f"captured {len(paths)} responses -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
