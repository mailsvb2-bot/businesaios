"""Compatibility entrypoint delegating to the canonical verified repair."""
from __future__ import annotations


def repair_main(argv: list[str]) -> int:
    from scripts.maintenance.reduce_ruff_debt import main

    return main(argv)


def main() -> int:
    return repair_main(["--profile", "typing-core-compat", "--apply-safe-fixes", "--stage-verified-fixes", "--gate", "full"])


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    raise SystemExit(main())
