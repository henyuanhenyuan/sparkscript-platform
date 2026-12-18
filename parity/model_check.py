#!/usr/bin/env python3
"""Check that the local Ollama runtime is reachable and the model is present."""

import argparse
import json
import sys
import urllib.error
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--embed", default="bge-m3:latest")
    args = parser.parse_args()

    try:
        with urllib.request.urlopen(f"{args.base.rstrip('/')}/api/tags", timeout=5) as response:
            names = [item.get("name") for item in json.load(response).get("models", [])]
    except (urllib.error.URLError, TimeoutError) as error:
        print(f"unreachable: {error}")
        return 1

    print(f"reachable: {args.base}")
    print(f"models: {', '.join(names)}")
    missing = [name for name in (args.model, args.embed) if name not in names]
    if missing:
        print(f"missing: {', '.join(missing)}")
        return 1
    print("model check: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
