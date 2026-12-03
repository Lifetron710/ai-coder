# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: scripts/check_setup.py — Check dependencies, personal keys, and optional connectivity.
"""Run from the checkout with python scripts/check_setup.py [--ping]."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import sys
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path

# Direct script execution starts sys.path in scripts/. Use this checkout's package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_coder.config import Settings, load_settings


async def _ping(settings: Settings) -> bool:
    """Send one request per label with retries disabled and usage kept in memory."""
    from ai_coder.llm_client import GeminiTransport, InstrumentedLLMClient, LLMError
    from ai_coder.usage import UsageTracker

    tracker = UsageTracker(None)
    success = True
    async with aclosing(GeminiTransport()) as transport:
        for label, key in settings.api_keys:
            # Probe this exact credential once, including a backup that normally stays idle.
            probe = replace(settings, api_keys=((label, key),), llm_max_attempts=1)
            client = InstrumentedLLMClient(probe, tracker, transport=transport)
            try:
                await client.generate(
                    agent="setup_check", system_instruction="Reply briefly.",
                    prompt="Reply OK.", max_output_tokens=1024,
                )
            except LLMError as exc:
                print(f"{label}: failed (call {exc.call_id}): {exc.detail}")
                success = False
            else:
                print(f"{label}: OK")
    print("Usage:", json.dumps(tracker.usage_report(), sort_keys=True))
    return success


def main() -> int:
    """Report dependency imports and credential labels, reserving network I/O for --ping."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ping", action="store_true", help="Send one live request per configured key")
    args = parser.parse_args()
    settings = load_settings(require_keys=False)
    print(f"Model: {settings.model_id}")
    labels = [label for label, _ in settings.api_keys]
    print("Configured keys: " + ", ".join(labels) if labels else "No configured keys.")
    ready = bool(labels)
    for module in ("mcp", "google.genai", "streamlit", "dotenv", "pytest", "pypdf", "docx"):
        try:
            importlib.import_module(module)
        except Exception as exc:
            print(f"{module}: import failed ({type(exc).__name__})")
            ready = False
        else:
            print(f"{module}: OK")
    if args.ping and ready:
        ready = asyncio.run(_ping(settings))
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
