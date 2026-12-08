"""Measurement runs in dev; parser imports stay in the selected tool environment."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runners.runtime import supervise

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("runner", "input", "out", "settings", "worker-python"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    result = supervise(args.runner, args.input, args.out, json.loads(args.settings), args.worker_python)
    print(f"{args.runner}: {result['status']}" + (f": {result['error']}" if result["error"] else ""), flush=True)
    raise SystemExit(0 if result["status"] in ("ok", "truncated") else 1)
