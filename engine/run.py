"""CLI entry point for SOE Stabilizer Radar engine."""

from __future__ import annotations

import sys
from .pipeline import run_pipeline


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "update"
    if cmd == "update":
        run_pipeline()
        return 0
    print(f"Unknown command: {cmd}. Usage: python3 -m engine.run update", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
