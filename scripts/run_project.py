# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: scripts/run_project.py — Replay the example and tests from a saved run.
"""Replay a generated project using its local fixtures."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Direct script execution starts sys.path in scripts/. Import the checkout's package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_coder.config import load_settings
from ai_coder.run_store import RunStore
from ai_coder.runner import format_execution, run_project


def main() -> int:
    """Print a saved project's execution report and return the subprocess outcome."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="Directory name of a saved run under runs/")
    parser.add_argument("--no-save", action="store_true", help="Print results without updating saved reports")
    args = parser.parse_args()
    settings = load_settings(require_keys=False)
    try:
        store = RunStore.open(settings.runs_dir, args.run_id)
    except (FileNotFoundError, ValueError) as exc:
        available = ", ".join(run["run_id"] for run in RunStore.list_runs(settings.runs_dir))
        parser.exit(2, f"{exc}\nAvailable runs: {available or '(none)'}\n")
    result = run_project(store.run_dir, settings, save=not args.no_save)
    print(format_execution(result, settings.pass_threshold), end="")
    return result.exit_code or int(not result.meets_threshold)


if __name__ == "__main__":
    # A piped Windows console may otherwise reject Unicode printed by the example.
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
