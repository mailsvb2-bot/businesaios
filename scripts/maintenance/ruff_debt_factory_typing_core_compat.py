"""Compatibility entrypoint; all repairs use the canonical verified transaction."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.maintenance.reduce_ruff_debt import main as repair_main


def main() -> int:
    return repair_main(["--profile", "typing-core-compat", "--apply-safe-fixes", "--stage-verified-fixes", "--gate", "full"])


if __name__ == "__main__":
    raise SystemExit(main())
