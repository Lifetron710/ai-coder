# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: scripts/run_project.py — CLI entry point to replay a generated run offline.
"""Replay example.py and pytest for an existing run without requiring Gemini API keys."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Direct script execution places scripts/ at sys.path[0]; add repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_coder.config import load_settings
from ai_coder.run_store import RunStore
from ai_coder.runner import run_project


def _print_available_runs(runs_dir: Path) -> None:
    """Print available run IDs to stderr when the requested run cannot be found."""
    available = RunStore.list_runs(runs_dir)
    if not available:
        print(f"No runs found in {runs_dir}.", file=sys.stderr)
        return
    print("Available runs:", file=sys.stderr)
    for entry in available:
        proj = f" ({entry['project_name']})" if entry.get("project_name") else ""
        print(
            f"  - {entry['run_id']}  [state={entry.get('state', 'unknown')}]"
            f"{proj}",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute the saved project, print output/metrics, and return exit code."""
    parser = argparse.ArgumentParser(
        description="Run example.py and pytest inside runs/<run-id>/project without API keys."
    )
    parser.add_argument("run_id", help="Run identifier under runs/ (e.g. 20261202-120000-a1b2c3)")
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Do not overwrite execution_output.json / execution_output.txt in the run directory.",
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=None,
        help="Optional override for the runs/ root directory.",
    )
    args = parser.parse_args(argv)

    # Replay never requires Gemini API keys.
    settings = load_settings(require_keys=False)
    runs_dir = args.runs_dir.resolve() if args.runs_dir is not None else settings.runs_dir

    try:
        store = RunStore.open(runs_dir, args.run_id)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        _print_available_runs(runs_dir)
        return 2

    result = run_project(store.run_dir, settings, save=not args.no_save)
    ex = result.example
    ts = result.tests
    sm = result.summary
    meets_threshold = (
        sm.collected >= settings.min_tests and sm.pass_rate >= settings.pass_threshold
    )

    print(f"=== Run: {store.run_id} ===")
    print(f"\n--- Example (exit={ex.exit_code}, duration={ex.duration_s:.2f}s"
          f"{', TIMED OUT' if ex.timed_out else ''}) ---")
    if ex.stdout:
        print(ex.stdout.rstrip())
    if ex.stderr:
        print("[stderr]", file=sys.stderr)
        print(ex.stderr.rstrip(), file=sys.stderr)

    print(f"\n--- Test Summary (exit={ts.exit_code}, duration={ts.duration_s:.2f}s"
          f"{', TIMED OUT' if ts.timed_out else ''}) ---")
    print(
        f"Collected : {sm.collected}\n"
        f"Passed    : {sm.passed}\n"
        f"Failed    : {sm.failed}\n"
        f"Errors    : {sm.errors}\n"
        f"Skipped   : {sm.skipped}\n"
        f"Pass rate : {sm.pass_rate * 100:.1f}% "
        f"(threshold >= {settings.min_tests} tests & {settings.pass_threshold * 100:.0f}%: "
        f"{'MET' if meets_threshold else 'NOT MET'})"
    )

    if sm.failures:
        print("\n--- Failure Details ---")
        for failure in sm.failures:
            print(f"[{failure['kind'].upper()}] {failure['test_id']}: {failure['message']}")
            if failure.get("traceback"):
                print(failure["traceback"])
                print()

    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
