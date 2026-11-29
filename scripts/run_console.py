"""Windowed entry point built as consoleDND.exe for the owner installer."""

import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "src"))
    from rpg_vkr.console import main as run

    try:
        return run()
    except Exception as error:
        if "--smoke-test" in sys.argv:
            from rpg_vkr.diagnostics import record_error
            from rpg_vkr.self_check import write_report

            record_error(error)
            path = sys.argv[sys.argv.index("--report") + 1] if "--report" in sys.argv else None
            write_report(path, {"ok": False, "error_type": type(error).__name__})
            return 1
        from rpg_vkr.diagnostics import show_error

        show_error(error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
