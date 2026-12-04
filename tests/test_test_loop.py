# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_test_loop.py — Exercise the test/fix loop against an offline number package.
"""Run generated pytest suites, agent handoffs and snapshot restoration with scripted replies."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from ai_coder.agents.prompts import CODING_FIX_SYSTEM
from ai_coder.agents.testing_agent import TestingAgent as SuiteAgent
from ai_coder.config import Settings
from ai_coder.events import StageError
from ai_coder.llm_client import InstrumentedLLMClient, TransportError
from ai_coder.mcp_client import ArtifactClient
from ai_coder.run_store import RunStore
from ai_coder.runner import run_tests
from ai_coder.test_loop import LoopOutcome, TestFixLoop as FixLoop
from ai_coder.usage import UsageTracker
from ai_coder.worker_pool import CodingWorkerPool
from tests.fakes import FakeTransport

_APP = "numbers_app/core.py"
_SUITE = "tests/test_identity.py"
_QUOTE = "Return the input integer unchanged."
_PLAN = {
    "package": "numbers_app",
    "requirements": [{"id": "REQ-01", "text": _QUOTE, "source_quote": _QUOTE, "priority": "must"}],
    "public_interface": [{
        "module": _APP, "name": "identity", "kind": "function",
        "signature": "def identity(value: int) -> int", "behavior": _QUOTE,
        "raises": [], "req_ids": ["REQ-01"],
    }],
    "tasks": [{"id": "T1", "files": [_APP, "numbers_app/__init__.py"], "depends_on": []}],
    "test_strategy": {"target_count": 10},
}


def _app(broken: tuple[int, ...]) -> str:
    """Produce a deliberately incorrect return value for precisely the specified inputs."""
    return f"def identity(value: int) -> int:\n    return -1 if value in {broken!r} else value\n"


def _suite(*, wrong_answer: bool = False, version: int = 0, count: int = 10) -> str:
    """Generate traceable tests, optionally introducing one independently repairable test bug."""
    source = f"# revision {version}\nfrom numbers_app.core import identity\n"
    for number in range(count):
        expected = 99 if wrong_answer and number == 9 else number
        source += (
            f'\n\ndef test_number_{number}():\n    """REQ-01 preserves the input."""\n'
            f"    assert identity({number}) == {expected}\n"
        )
    return source


def _initial_suite(source: str, count: int = 10) -> dict:
    """Describe the generated tests and the requirement that supplies their oracle."""
    return {
        "files": [{"path": _SUITE, "content": source}],
        "test_plan": [
            {"test_id": f"{_SUITE}::test_number_{i}", "req_ids": ["REQ-01"],
             "derivation": f"Identity applied to {i} gives {i}."} for i in range(count)
        ],
    }


def _triage(app_bugs: tuple[int, ...], test_bug: bool = False, update: str | None = None) -> dict:
    """Explain each actual failure independently of the implementation's result."""
    verdicts = []
    for number in (*app_bugs, *((9,) if test_bug else ())):
        is_test_bug = test_bug and number == 9
        verdicts.append({
            "test_id": f"{_SUITE}::test_number_{number}",
            "classification": "TEST_BUG" if is_test_bug else "APP_BUG",
            "confidence": 1.0, "req_ids": ["REQ-01"], "requirement_quote": _QUOTE,
            "derivation": f"The input is {number}, so identity must return {number}.",
            "expected": str(number), "actual": str(number if is_test_bug else -1),
            "target_file": _SUITE if is_test_bug else _APP, "target_symbol": "identity",
            "bug_report": "Correct the expected value." if is_test_bug else "Return the input.",
        })
    return {
        "verdicts": verdicts, "summary": "Checked against REQ-01.",
        "test_file_updates": [] if update is None else [{"path": _SUITE, "content": update}],
    }


def _fix(broken: tuple[int, ...], disputes: list[dict] | None = None) -> dict:
    """Return an application-only coding agent edit with optional requirement evidence."""
    return {"files": [{"path": _APP, "content": _app(broken)}], "disputes": disputes or [],
            "notes": "Revised integer handling."}


def _project(tmp_path: Path, broken: tuple[int, ...], retries: int = 3) -> tuple[RunStore, Settings]:
    """Create isolated run storage and its initial application before agents start."""
    settings = Settings(
        model_id="offline", api_keys=(("primary", "offline-key"),), repo_root=Path.cwd(),
        runs_dir=tmp_path, target_tests=10, llm_max_attempts=1, max_test_retries=retries,
    )
    store = RunStore.create(tmp_path, _QUOTE, [])
    store.write_json("build_plan.json", _PLAN)
    store.write_text(f"project/{_APP}", _app(broken))
    store.write_text("project/numbers_app/__init__.py", "")
    return store, settings


async def _run(store: RunStore, settings: Settings, replies: list[dict | TransportError],
               calls: list[tuple[str, str]]) -> LoopOutcome:
    """Use the real testing and coding agents and reserve the fake for provider replies."""
    sequence = iter(replies)

    def respond(system: str, prompt: str) -> str | TransportError:
        """Record the evidence each agent receives before consuming its scripted response."""
        calls.append((system, prompt))
        reply = next(sequence)
        return reply if isinstance(reply, TransportError) else json.dumps(reply)

    llm = InstrumentedLLMClient(settings, UsageTracker(store.run_dir), transport=FakeTransport(respond))
    pool = CodingWorkerPool(settings=settings, llm=llm, store=store)
    async with ArtifactClient(store.run_dir, "testing", "testing_agent", store.logger) as artifacts:
        agent = SuiteAgent("testing_agent", llm, artifacts, settings, store.logger, store.run_id)
        loop = FixLoop(settings=settings, store=store, testing_agent=agent, pool=pool)
        return await loop.run(_PLAN)


def test_only_application_bugs_reach_owner_and_passing_retry_stops(tmp_path: Path) -> None:
    """Group two app bugs for one owner and correct the third failure on the testing side."""
    store, settings = _project(tmp_path, (7, 8))
    replies = [_initial_suite(_suite(wrong_answer=True)), _triage((7, 8), True, _suite()), _fix(())]
    calls = []
    outcome = asyncio.run(_run(store, settings, replies, calls))
    assert [(a.attempt, a.passed, a.collected) for a in outcome.history] == [(0, 7, 10), (1, 10, 10)]
    assert outcome.met_threshold and outcome.best_attempt == 1
    coding_calls = [prompt for system, prompt in calls if system == CODING_FIX_SYSTEM]
    assert len(coding_calls) == 1
    prompt = coding_calls[0]
    reports, _ = json.JSONDecoder().raw_decode(prompt.split("=== BUG REPORTS / TRIAGE VERDICTS ===\n")[1])
    assert {v["test_id"] for v in reports} == {f"{_SUITE}::test_number_7", f"{_SUITE}::test_number_8"}
    assert all(v["classification"] == "APP_BUG" for v in reports)
    assert f"--- READ-ONLY FILE: {_SUITE} ---" in prompt
    assert store.read_json("reports/test_loop_summary.json")["triage_totals"] == {"APP_BUG": 2, "TEST_BUG": 1}


def test_budget_restores_best_app_and_tests_and_reexamines_disputes(tmp_path: Path) -> None:
    """After three retries, return the seven-pass version with its contemporaneous suite."""
    store, settings = _project(tmp_path, (6, 7, 8, 9))
    dispute = {"test_id": f"{_SUITE}::test_number_6", "reason": "RECHECK-IDENTITY-EVIDENCE",
               "req_ids": ["REQ-01"], "quote": _QUOTE}
    replies = [_initial_suite(_suite())]
    for attempt, (before, after) in enumerate([
        ((6, 7, 8, 9), (7, 8, 9)),
        ((7, 8, 9), (5, 6, 7, 8, 9)),
        ((5, 6, 7, 8, 9), (4, 5, 6, 7, 8, 9)),
    ], start=1):
        replies.extend([_triage(before, update=_suite(version=attempt)),
                        _fix(after, [dispute] if attempt == 1 else [])])
    calls = []
    outcome = asyncio.run(_run(store, settings, replies, calls))
    assert [r.passed for r in outcome.history] == [6, 7, 5, 4]
    assert outcome.best_attempt == 1 and not outcome.met_threshold
    assert store.read_text(f"project/{_APP}") == _app((7, 8, 9))
    assert store.read_text(f"project/{_SUITE}") == _suite(version=1)
    assert "RECHECK-IDENTITY-EVIDENCE" in calls[3][1]
    summary = store.read_json("reports/test_loop_summary.json")
    assert summary["best_attempt"] == 1 and len(summary["history"]) == 4


def test_triage_rejects_tautological_replacement(tmp_path: Path) -> None:
    """Keep the previous valid tests when a generated update would mask an assertion failure."""
    store, settings = _project(tmp_path, (7, 8), retries=1)
    initial = _suite(wrong_answer=True)
    invalid = initial.replace("assert identity(9) == 99", "assert True")
    replies = [_initial_suite(initial), _triage((7, 8), True, invalid), _fix(())]
    outcome = asyncio.run(_run(store, settings, replies, []))
    report = store.read_json("reports/triage_attempt_1.json")
    assert report["rejected_updates"] and not report["applied_updates"]
    assert store.read_text(f"project/{_SUITE}") == initial
    assert outcome.best.passed == 9


def test_interrupted_fix_restores_edits_after_latest_snapshot(tmp_path: Path) -> None:
    """Roll back a test-side edit if the coding model fails before the retry can be scored."""
    store, settings = _project(tmp_path, (7, 8))
    initial = _suite(wrong_answer=True)
    replies = [_initial_suite(initial), _triage((7, 8), True, _suite()),
               TransportError("Offline interruption", 400, False, False, False, False)]
    with pytest.raises(StageError) as caught:
        asyncio.run(_run(store, settings, replies, []))
    assert caught.value.stage == "test_loop"
    assert store.read_text(f"project/{_SUITE}") == initial
    summary = store.read_json("reports/test_loop_summary.json")
    assert summary["interrupted"] == "test_loop" and summary["best_attempt"] == 0


def test_count_extensions_and_audit_repair_precede_attempt_zero(tmp_path: Path) -> None:
    """Allow two count extensions and a separate audit repair without using any retries."""
    store, settings = _project(tmp_path, (), retries=0)
    faulty = _suite().replace("assert identity(9) == 9", "assert True")
    calls = []
    replies = [_initial_suite(_suite(count=4), 4), _initial_suite(_suite(count=7), 7),
               _initial_suite(faulty), _initial_suite(_suite())]
    outcome = asyncio.run(_run(store, settings, replies, calls))
    assert len(calls) == 4
    assert "currently 4 collected" in calls[1][1] and "currently 7 collected" in calls[2][1]
    assert "=== AUDIT FINDINGS ===" in calls[3][1]
    assert outcome.met_threshold and outcome.best_attempt == 0 and len(outcome.history) == 1
    assert store.read_text(f"snapshots/attempt_0/{_SUITE}") == _suite()


def test_cancelled_pytest_finishes_before_retry_snapshot_is_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancellation during pytest must restore the measured baseline after its last write."""
    store, settings = _project(tmp_path, (7, 8))
    initial = _suite(wrong_answer=True)
    replies = [_initial_suite(initial), _triage((7, 8), True, _suite()), _fix(())]

    async def cancel_retry() -> None:
        """Hold retry pytest open so cancellation arrives before its final project write."""
        loop = asyncio.get_running_loop()
        running = asyncio.Event()
        release = threading.Event()

        def run_until_released(project: Path, junit_path: Path, timeout: int):
            """Run the baseline normally and emulate a retry test that writes a file."""
            if junit_path.stem == "junit_attempt_1":
                loop.call_soon_threadsafe(running.set)
                assert release.wait(10)
                (project / "retry-output.txt").write_text("unfinished attempt", encoding="utf-8")
            return run_tests(project, junit_path, timeout)

        monkeypatch.setattr("ai_coder.test_loop.run_tests", run_until_released)
        task = asyncio.create_task(_run(store, settings, replies, []))
        try:
            await asyncio.wait_for(running.wait(), 60)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_retry())
    assert store.read_text(f"project/{_APP}") == _app((7, 8))
    assert store.read_text(f"project/{_SUITE}") == initial
    assert not store.exists("project/retry-output.txt")
    summary = store.read_json("reports/test_loop_summary.json")
    assert summary["interrupted"] == "test_loop" and summary["best_attempt"] == 0


def test_release_project_repairs_even_above_eighty_percent(tmp_path: Path, monkeypatch) -> None:
    import copy

    plan = copy.deepcopy(_PLAN)
    plan["tasks"][0]["files"].append("scripts/run_all_tests.py")
    monkeypatch.setitem(_PLAN, "tasks", plan["tasks"])
    store, settings = _project(tmp_path, (9,))
    replies = [_initial_suite(_suite()), _triage((9,)), _fix(())]
    outcome = asyncio.run(_run(store, settings, replies, []))
    assert [record.passed for record in outcome.history] == [9, 10]
    assert outcome.met_threshold
