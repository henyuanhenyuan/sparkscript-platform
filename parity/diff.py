#!/usr/bin/env python3
"""Compare two golden snapshots with timestamps normalized."""

import argparse
import json
import re
import sys

from deepdiff import DeepDiff

TIME_KEYS = {
    "capturedAt",
    "createdAt",
    "updatedAt",
    "checkedAt",
    "confirmedAt",
    "completedAt",
    "exportedAt",
    "reviewedAt",
    "rejectedAt",
    "at",
}
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$")


def normalize(value, key=None):
    if isinstance(value, dict):
        return {k: normalize(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [normalize(item) for item in value]
    if key in TIME_KEYS and isinstance(value, str) and ISO.match(value):
        return "<timestamp>"
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("old")
    parser.add_argument("new")
    args = parser.parse_args()

    with open(args.old, encoding="utf-8") as handle:
        old = normalize(json.load(handle))
    with open(args.new, encoding="utf-8") as handle:
        new = normalize(json.load(handle))

    difference = DeepDiff(old, new, ignore_order=False, verbose_level=2)
    if not difference:
        print("0 difference(s)")
        return 0

    print(json.dumps(difference.to_dict(), ensure_ascii=False, indent=2, default=str))
    print(f"{len(difference)} difference group(s)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
