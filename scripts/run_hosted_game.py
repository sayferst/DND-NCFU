"""Thin game-client entry point, built as DND-NCFU.exe."""

import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from rpg_vkr.hosted_app import main as run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
