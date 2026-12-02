# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_test_loop.py — Offline FakeTransport tests for TestFixLoop and Coordinator.
"""Verify failure triage routing, 3-retry rollback to best snapshot, audit rejection, and e2e replay."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_coder.agents.testing_agent import TestingAgent
from ai_coder.agents.testing_prompts import TEST_WRITER_SYSTEM, TRIAGE_SYSTEM
from ai_coder.config import Settings
from ai_coder.coordinator import Coordinator
from ai_coder.llm_client import InstrumentedLLMClient
from ai_coder.mcp_client import ArtifactClient
from ai_coder.run_store import RunStore
from ai_coder.runner import run_tests
from ai_coder.test_loop import TestFixLoop
from ai_coder.usage import UsageTracker
from ai_coder.worker_pool import CodingWorkerPool
from tests.fakes import FakeTransport

_FAKE_KEYS = (
    ("student_1", "fake-key-1"),
    ("student_2", "fake-key-2"),
    ("student_3", "fake-key-3"),
    ("student_4", "fake-key-4"),
)


def _make_settings(tmp_path: Path) -> Settings:
    """Construct test Settings isolated inside tmp_path."""
    return Settings(
        model_id="gemini-4-hydrogen",
        api_keys=_FAKE_KEYS,
        repo_root=Path(__file__).resolve().parents[1],
        runs_dir=tmp_path / "runs",
        min_tests=10,
        target_tests=10,
        pass_threshold=0.80,
        max_test_retries=3,
        llm_max_attempts=2,
        key_cooldown_s=1.0,
        example_timeout_s=15,
        pytest_timeout_s=30,
        mcp_timeout_s=30.0,
    )


def _score_plan() -> dict:
    """Build a valid 2-task build_plan.json for a deterministic score_board package."""
    return {
        "project_name": "Score Board",
        "package": "score_board",
        "summary": "Computes clamped scores, filtered totals, and formatted leaderboard lines.",
        "requirements": [
            {
                "id": "REQ-01",
                "text": "clamp_score(value, low=0, high=100) clamps value into [low, high] inclusive and raises ValueError if low > high.",
                "source_quote": "clamp_score clamps value into [low, high] inclusive and raises ValueError if low > high.",
                "priority": "must",
            },
            {
                "id": "REQ-02",
                "text": "top_scores(scores, k=3) returns the top k scores sorted descending and raises ValueError if k < 1.",
                "source_quote": "top_scores returns the top k scores sorted descending and raises ValueError if k < 1.",
                "priority": "must",
            },
            {
                "id": "REQ-03",
                "text": "summary_label(scores) formats 'count=<n>,max=<m>' or 'empty' when scores is empty.",
                "source_quote": "summary_label formats 'count=<n>,max=<m>' or 'empty' when scores is empty.",
                "priority": "should",
            },
        ],
        "assumptions": [
            {
                "id": "ASM-01",
                "text": "Input scores are integers.",
                "req_ids": ["REQ-01", "REQ-02"],
            }
        ],
        "edge_cases": [
            {
                "id": "EDGE-01",
                "text": "low > high in clamp_score.",
                "expected_behavior": "Raise ValueError.",
                "req_ids": ["REQ-01"],
            },
            {
                "id": "EDGE-02",
                "text": "k < 1 in top_scores.",
                "expected_behavior": "Raise ValueError.",
                "req_ids": ["REQ-02"],
            },
        ],
        "io_formats": [
            {
                "name": "ScoresList",
                "description": "List of integer scores.",
                "example": "[10, 50, 90]",
            }
        ],
        "public_interface": [
            {
                "module": "score_board/core.py",
                "name": "clamp_score",
                "kind": "function",
                "signature": "def clamp_score(value: int, low: int = 0, high: int = 100) -> int:",
                "behavior": "Clamps value into [low, high].",
                "raises": ["ValueError: when low > high"],
                "req_ids": ["REQ-01"],
            },
            {
                "module": "score_board/core.py",
                "name": "top_scores",
                "kind": "function",
                "signature": "def top_scores(scores: list[int], k: int = 3) -> list[int]:",
                "behavior": "Returns top k scores descending.",
                "raises": ["ValueError: when k < 1"],
                "req_ids": ["REQ-02"],
            },
            {
                "module": "score_board/core.py",
                "name": "summary_label",
                "kind": "function",
                "signature": "def summary_label(scores: list[int]) -> str:",
                "behavior": "Formats count and max or 'empty'.",
                "raises": [],
                "req_ids": ["REQ-03"],
            },
        ],
        "external_services": [],
        "entry_point": {
            "module": "score_board/__main__.py",
            "launch_command": "python -m score_board",
        },
        "dependencies": ["pytest"],
        "tasks": [
            {
                "id": "T1",
                "title": "Core score operations",
                "description": "Implement score_board package and core functions.",
                "files": ["score_board/__init__.py", "score_board/core.py"],
                "depends_on": [],
                "interface_items": ["clamp_score", "top_scores", "summary_label"],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03"],
                "acceptance": ["All core functions match signatures and edge cases."],
            },
            {
                "id": "T2",
                "title": "CLI, example, and docs",
                "description": "Implement __main__.py, example.py, README.md, requirements.txt.",
                "files": [
                    "score_board/__main__.py",
                    "example.py",
                    "README.md",
                    "requirements.txt",
                ],
                "depends_on": ["T1"],
                "interface_items": [],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03"],
                "acceptance": ["example.py runs offline and exits 0."],
            },
        ],
        "test_strategy": {
            "target_count": 10,
            "focus": ["REQ-01 clamping", "REQ-02 ranking", "EDGE-01/02 validation"],
        },
    }


def _core_py_source(*, fix_clamp_high: bool, fix_top_order: bool, break_extra: int = 0) -> str:
    """Generate score_board/core.py with controllable application bugs."""
    high_expr = "min(high, value)" if fix_clamp_high else "min(high - 1, value)"
    sort_reverse = "True" if fix_top_order else "False"
    empty_label = "'empty'" if break_extra < 1 else "'none'"
    low_offset = "low" if break_extra < 2 else "low + 5"
    k_guard = "if k < 1:\n        raise ValueError('k must be >= 1')" if break_extra < 3 else "pass"

    return (
        "# Generated by SWE 119 AI Coder (run test, task T1, coding_agent_1)\n"
        "def clamp_score(value: int, low: int = 0, high: int = 100) -> int:\n"
        "    if low > high:\n"
        "        raise ValueError('low must be <= high')\n"
        f"    return max({low_offset}, {high_expr})\n\n"
        "def top_scores(scores: list[int], k: int = 3) -> list[int]:\n"
        f"    {k_guard}\n"
        f"    return sorted(scores, reverse={sort_reverse})[:k]\n\n"
        "def summary_label(scores: list[int]) -> str:\n"
        "    if not scores:\n"
        f"        return {empty_label}\n"
        "    return f'count={len(scores)},max={max(scores)}'\n"
    )


def _seed_project(store: RunStore, plan: dict, core_src: str) -> None:
    """Write initial project files into store so TestFixLoop can run standalone."""
    store.write_json("build_plan.json", plan)
    store.write_text(
        "project/score_board/__init__.py",
        "# Generated by SWE 119 AI Coder (run test, task T1, coding_agent_1)\n"
        "from .core import clamp_score, summary_label, top_scores\n",
    )
    store.write_text("project/score_board/core.py", core_src)
    store.write_text(
        "project/score_board/__main__.py",
        "# Generated by SWE 119 AI Coder (run test, task T2, coding_agent_2)\n"
        "from .core import summary_label\nprint(summary_label([10, 20]))\n",
    )
    store.write_text(
        "project/example.py",
        "# Generated by SWE 119 AI Coder (run test, task T2, coding_agent_2)\n"
        "from score_board.core import clamp_score, summary_label, top_scores\n"
        "print(clamp_score(50), top_scores([10, 30, 20], 2), summary_label([10, 30]))\n",
    )
    store.write_text("project/README.md", "# Score Board\n")
    store.write_text("project/requirements.txt", "pytest\n")


def _suite_source(*, fix_test_bug: bool, tautology_on_test_10: bool = False) -> str:
    """Generate a 10-test pytest suite with 1 controllable TEST_BUG on test_10."""
    if tautology_on_test_10:
        test_10_body = "    assert True\n"
    elif fix_test_bug:
        test_10_body = "    assert summary_label([10, 25]) == 'count=2,max=25'\n"
    else:
        # Hallucinated expectation ('total=35' contradicts REQ-03 'count=<n>,max=<m>').
        test_10_body = "    assert summary_label([10, 25]) == 'total=35'\n"

    return (
        "# Generated by SWE 119 AI Coder (run test, task testing, testing_agent)\n"
        "import pytest\n"
        "from score_board.core import clamp_score, summary_label, top_scores\n\n"
        "def test_01_clamp_middle():\n"
        '    """REQ-01: in-range value unchanged."""\n'
        "    assert clamp_score(42, 0, 100) == 42\n\n"
        "def test_02_clamp_below_low():\n"
        '    """REQ-01: value below low clamps to low."""\n'
        "    assert clamp_score(-5, 0, 100) == 0\n\n"
        "def test_03_clamp_above_high():\n"
        '    """REQ-01: value above high clamps to exact high (APP_BUG #1 when high-1)."""\n'
        "    assert clamp_score(150, 0, 100) == 100\n\n"
        "def test_04_clamp_invalid_bounds():\n"
        '    """EDGE-01: low > high raises ValueError."""\n'
        "    with pytest.raises(ValueError):\n"
        "        clamp_score(10, 50, 20)\n\n"
        "def test_05_top_scores_descending():\n"
        '    """REQ-02: top_scores returns highest k descending (APP_BUG #2 when ascending)."""\n'
        "    assert top_scores([10, 90, 40, 70], 2) == [90, 70]\n\n"
        "def test_06_top_scores_single():\n"
        '    """REQ-02: single element list."""\n'
        "    assert top_scores([55], 1) == [55]\n\n"
        "def test_07_top_scores_invalid_k():\n"
        '    """EDGE-02: k < 1 raises ValueError."""\n'
        "    with pytest.raises(ValueError):\n"
        "        top_scores([1, 2, 3], 0)\n\n"
        "def test_08_summary_empty():\n"
        '    """REQ-03: empty list returns empty."""\n'
        "    assert summary_label([]) == 'empty'\n\n"
        "def test_09_summary_single():\n"
        '    """REQ-03: single score summary."""\n'
        "    assert summary_label([88]) == 'count=1,max=88'\n\n"
        "def test_10_summary_multiple():\n"
        '    """REQ-03: multiple score summary."""\n'
        f"{test_10_body}"
    )


def _write_suite_reply(test_src: str) -> str:
    """Wrap test_src in the JSON schema expected by TestingAgent.write_suite."""
    return json.dumps({
        "files": [{"path": "tests/test_core.py", "content": test_src}],
        "test_plan": [
            {
                "test_id": f"tests/test_core.py::test_{i:02d}",
                "req_ids": ["REQ-01"],
                "derivation": "Derived from brief.",
            }
            for i in range(1, 11)
        ],
    })


def test_loop_routes_only_app_bugs_and_stops_at_attempt_1(tmp_path: Path) -> None:
    """Attempt 0 has 1 TEST_BUG + 2 APP_BUG (7/10); only APP_BUG reaches coding; attempt 1 hits 100%."""
    plan = _score_plan()
    settings = _make_settings(tmp_path)
    brief = "\n".join(r["source_quote"] for r in plan["requirements"])
    store = RunStore.create(settings.runs_dir, brief, [])
    # Initial app has 2 APP_BUGs: clamp_high off-by-one and top_scores sorted ascending.
    _seed_project(store, plan, _core_py_source(fix_clamp_high=False, fix_top_order=False))

    coding_prompts_received: list[str] = []

    def script(system_instruction: str, prompt: str) -> str:
        if system_instruction == TEST_WRITER_SYSTEM:
            return _write_suite_reply(_suite_source(fix_test_bug=False))
        if system_instruction == TRIAGE_SYSTEM:
            return json.dumps({
                "verdicts": [
                    {
                        "test_id": "tests/test_core.py::test_03_clamp_above_high",
                        "classification": "APP_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-01"],
                        "requirement_quote": "clamp_score clamps value into [low, high] inclusive",
                        "derivation": "clamp_score(150, 0, 100) must equal 100, got 99.",
                        "expected": "100",
                        "actual": "99",
                        "target_file": "score_board/core.py",
                        "target_symbol": "clamp_score",
                        "bug_report": "clamp_score uses high - 1 instead of high.",
                    },
                    {
                        "test_id": "tests/test_core.py::test_05_top_scores_descending",
                        "classification": "APP_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-02"],
                        "requirement_quote": "top_scores returns the top k scores sorted descending",
                        "derivation": "Top 2 of [10, 90, 40, 70] descending is [90, 70].",
                        "expected": "[90, 70]",
                        "actual": "[10, 40]",
                        "target_file": "score_board/core.py",
                        "target_symbol": "top_scores",
                        "bug_report": "top_scores sorts ascending instead of descending.",
                    },
                    {
                        "test_id": "tests/test_core.py::test_10_summary_multiple",
                        "classification": "TEST_BUG",
                        "confidence": 0.98,
                        "req_ids": ["REQ-03"],
                        "requirement_quote": "summary_label formats 'count=<n>,max=<m>'",
                        "derivation": "For [10, 25], count=2,max=25 (not total=35).",
                        "expected": "count=2,max=25",
                        "actual": "count=2,max=25",
                        "target_file": "",
                        "target_symbol": "",
                        "bug_report": "Fixed hallucinated assertion in test_10_summary_multiple.",
                    },
                ],
                "test_file_updates": [
                    {
                        "path": "tests/test_core.py",
                        "content": _suite_source(fix_test_bug=True),
                    }
                ],
                "summary": "2 APP_BUG in score_board/core.py and 1 TEST_BUG in tests/test_core.py.",
            })

        # Coding fix worker call.
        coding_prompts_received.append(prompt)
        return json.dumps({
            "files": [
                {
                    "path": "score_board/core.py",
                    "content": _core_py_source(fix_clamp_high=True, fix_top_order=True),
                }
            ],
            "disputes": [],
            "notes": "Fixed inclusive upper clamp and descending sort.",
        })

    transport = FakeTransport(script, key_labels={k: lbl for lbl, k in _FAKE_KEYS})
    tracker = UsageTracker(store.run_dir)
    llm = InstrumentedLLMClient(settings, tracker, logger=store.logger, transport=transport)
    pool = CodingWorkerPool(settings=settings, llm=llm, store=store)

    async def _execute():
        async with ArtifactClient(
            store.run_dir, "testing", "testing_agent", store.logger, settings.mcp_timeout_s
        ) as test_artifacts:
            testing_agent = TestingAgent(
                "testing_agent", llm, test_artifacts, settings, store.logger, store.run_id
            )
            loop = TestFixLoop(
                settings=settings, store=store, testing_agent=testing_agent, pool=pool
            )
            return await loop.run(plan)

    outcome = asyncio.run(_execute())

    # Attempt 0 was 7/10 (0.70); Attempt 1 fixed all 3 failures -> 10/10 (1.0 >= 0.80) and stopped.
    assert len(outcome.history) == 2
    assert outcome.history[0].passed == 7
    assert outcome.history[1].passed == 10
    assert outcome.met_threshold is True
    assert outcome.best_attempt == 1

    # Verify ONLY the 2 APP_BUG verdicts reached coding_agent (never the TEST_BUG verdict).
    # Note: tests/test_core.py is attached as a read-only context file later in the prompt,
    # so inspect the BUG REPORTS / TRIAGE VERDICTS section specifically.
    assert len(coding_prompts_received) == 1
    coding_prompt = coding_prompts_received[0]
    reports_section = coding_prompt.split("=== BUG REPORTS / TRIAGE VERDICTS ===\n", 1)[1].split(
        "\n\n===", 1
    )[0]
    sent_reports = json.loads(reports_section)
    sent_test_ids = [r["test_id"] for r in sent_reports]
    assert sent_test_ids == [
        "tests/test_core.py::test_03_clamp_above_high",
        "tests/test_core.py::test_05_top_scores_descending",
    ]
    assert all(r["classification"] == "APP_BUG" for r in sent_reports)
    assert "TEST_BUG" not in coding_prompt
    pre_context = coding_prompt.split("=== CONTEXT FILES", 1)[0]
    assert "test_10_summary_multiple" not in pre_context


def test_loop_three_retries_restores_best_non_final_snapshot(tmp_path: Path) -> None:
    """When 80% is never reached across 3 retries, the strongest snapshot (attempt 1) is restored."""
    plan = _score_plan()
    settings = _make_settings(tmp_path)
    brief = "\n".join(r["source_quote"] for r in plan["requirements"])
    store = RunStore.create(settings.runs_dir, brief, [])
    # Start attempt 0 with break_extra=1 -> 6/10 passing (test_03, test_05, test_08, test_10 fail).
    _seed_project(
        store,
        plan,
        _core_py_source(fix_clamp_high=False, fix_top_order=False, break_extra=1),
    )

    retry_counter = {"triage": 0, "coding": 0}

    def script(system_instruction: str, prompt: str) -> str:
        if system_instruction == TEST_WRITER_SYSTEM:
            return _write_suite_reply(_suite_source(fix_test_bug=False))

        if system_instruction == TRIAGE_SYSTEM:
            retry_counter["triage"] += 1
            # Extract REQUIRED_VERDICT_TEST_IDS from prompt so every failure gets a valid APP_BUG verdict.
            marker = "REQUIRED_VERDICT_TEST_IDS (provide exactly one verdict for each): "
            line = next(ln for ln in prompt.splitlines() if ln.startswith(marker))
            failing_ids = json.loads(line[len(marker):])
            verdicts = [
                {
                    "test_id": tid,
                    "classification": "APP_BUG",
                    "confidence": 0.9,
                    "req_ids": ["REQ-01"],
                    "requirement_quote": "clamp_score clamps value into [low, high]",
                    "derivation": "Derived from spec.",
                    "expected": "spec",
                    "actual": "buggy",
                    "target_file": "score_board/core.py",
                    "target_symbol": "clamp_score",
                    "bug_report": f"Fix {tid}",
                }
                for tid in failing_ids
            ]
            return json.dumps({
                "verdicts": verdicts,
                "test_file_updates": [],
                "summary": f"Triage round {retry_counter['triage']}",
            })

        retry_counter["coding"] += 1
        rnd = retry_counter["coding"]
        if rnd == 1:
            # Attempt 1 reaches 7/10 (0.70 — best attempt, still below 0.80).
            src = _core_py_source(fix_clamp_high=True, fix_top_order=False, break_extra=1)
        elif rnd == 2:
            # Attempt 2 regresses to 6/10 (0.60).
            src = _core_py_source(fix_clamp_high=False, fix_top_order=False, break_extra=1)
        else:
            # Attempt 3 regresses further to 4/10 (0.40).
            src = _core_py_source(fix_clamp_high=False, fix_top_order=False, break_extra=3)

        return json.dumps({
            "files": [{"path": "score_board/core.py", "content": src}],
            "disputes": [],
            "notes": f"Coding round {rnd}",
        })

    transport = FakeTransport(script, key_labels={k: lbl for lbl, k in _FAKE_KEYS})
    tracker = UsageTracker(store.run_dir)
    llm = InstrumentedLLMClient(settings, tracker, logger=store.logger, transport=transport)
    pool = CodingWorkerPool(settings=settings, llm=llm, store=store)

    async def _execute():
        async with ArtifactClient(
            store.run_dir, "testing", "testing_agent", store.logger, settings.mcp_timeout_s
        ) as test_artifacts:
            testing_agent = TestingAgent(
                "testing_agent", llm, test_artifacts, settings, store.logger, store.run_id
            )
            loop = TestFixLoop(
                settings=settings, store=store, testing_agent=testing_agent, pool=pool
            )
            return await loop.run(plan)

    outcome = asyncio.run(_execute())

    # Initial attempt 0 + exactly 3 retries = 4 attempt records.
    assert retry_counter["triage"] == 3
    assert [r.attempt for r in outcome.history] == [0, 1, 2, 3]
    assert [r.passed for r in outcome.history] == [6, 7, 6, 4]
    assert outcome.met_threshold is False
    assert outcome.best_attempt == 1

    # Confirm project/ on disk was rolled back from attempt 3 (4/10) to attempt 1 (7/10).
    _, restored_summary = run_tests(
        store.project_dir, store.reports_dir / "junit_verify_restore.xml", timeout_s=30
    )
    assert restored_summary.passed == 7


def test_triage_rejects_assert_true_update_via_audit(tmp_path: Path) -> None:
    """A triage test_file_updates entry containing `assert True` is rejected before MCP write."""
    plan = _score_plan()
    settings = _make_settings(tmp_path)
    brief = "\n".join(r["source_quote"] for r in plan["requirements"])
    store = RunStore.create(settings.runs_dir, brief, [])
    # Only test_10 fails (9/10 passes if test_10 fails, wait: make 3 fail so loop enters retry 1).
    _seed_project(store, plan, _core_py_source(fix_clamp_high=False, fix_top_order=False))

    def script(system_instruction: str, _prompt: str) -> str:
        if system_instruction == TEST_WRITER_SYSTEM:
            return _write_suite_reply(_suite_source(fix_test_bug=False))
        if system_instruction == TRIAGE_SYSTEM:
            return json.dumps({
                "verdicts": [
                    {
                        "test_id": "tests/test_core.py::test_03_clamp_above_high",
                        "classification": "APP_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-01"],
                        "requirement_quote": "clamps value into [low, high]",
                        "derivation": "100 expected",
                        "expected": "100",
                        "actual": "99",
                        "target_file": "score_board/core.py",
                        "target_symbol": "clamp_score",
                        "bug_report": "Fix upper bound.",
                    },
                    {
                        "test_id": "tests/test_core.py::test_05_top_scores_descending",
                        "classification": "APP_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-02"],
                        "requirement_quote": "sorted descending",
                        "derivation": "[90, 70] expected",
                        "expected": "[90, 70]",
                        "actual": "[10, 40]",
                        "target_file": "score_board/core.py",
                        "target_symbol": "top_scores",
                        "bug_report": "Fix sort direction.",
                    },
                    {
                        "test_id": "tests/test_core.py::test_10_summary_multiple",
                        "classification": "TEST_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-03"],
                        "requirement_quote": "count=<n>,max=<m>",
                        "derivation": "Bad update turns test into assert True",
                        "expected": "count=2,max=25",
                        "actual": "count=2,max=25",
                        "target_file": "",
                        "target_symbol": "",
                        "bug_report": "Attempted tautological fix.",
                    },
                ],
                "test_file_updates": [
                    {
                        "path": "tests/test_core.py",
                        "content": _suite_source(fix_test_bug=False, tautology_on_test_10=True),
                    }
                ],
                "summary": "Tried to weaken test_10 into assert True.",
            })

        # Coding fixes the 2 APP_BUGs -> 9/10 pass (90% >= 80%), while test_10 stays untouched!
        return json.dumps({
            "files": [
                {
                    "path": "score_board/core.py",
                    "content": _core_py_source(fix_clamp_high=True, fix_top_order=True),
                }
            ],
            "disputes": [],
            "notes": "Fixed both app bugs.",
        })

    transport = FakeTransport(script, key_labels={k: lbl for lbl, k in _FAKE_KEYS})
    tracker = UsageTracker(store.run_dir)
    llm = InstrumentedLLMClient(settings, tracker, logger=store.logger, transport=transport)
    pool = CodingWorkerPool(settings=settings, llm=llm, store=store)

    async def _execute():
        async with ArtifactClient(
            store.run_dir, "testing", "testing_agent", store.logger, settings.mcp_timeout_s
        ) as test_artifacts:
            testing_agent = TestingAgent(
                "testing_agent", llm, test_artifacts, settings, store.logger, store.run_id
            )
            loop = TestFixLoop(
                settings=settings, store=store, testing_agent=testing_agent, pool=pool
            )
            return await loop.run(plan)

    outcome = asyncio.run(_execute())

    triage_report = store.read_json("reports/triage_attempt_1.json")
    assert triage_report["applied_updates"] == []
    assert len(triage_report["rejected_updates"]) == 1
    assert triage_report["rejected_updates"][0]["path"] == "tests/test_core.py"
    assert "assert True" in triage_report["rejected_updates"][0]["reason"]

    # On-disk test file still has original test_10 (not `assert True`), so 9/10 pass.
    on_disk_test = store.read_text("project/tests/test_core.py")
    assert "assert True" not in on_disk_test
    assert outcome.best.passed == 9


def test_coordinator_end_to_end_and_cli_replay(tmp_path: Path) -> None:
    """Full Coordinator pipeline with FakeTransport produces a replayable succeeded run."""
    plan = _score_plan()
    settings = _make_settings(tmp_path)
    brief = "\n".join(r["source_quote"] for r in plan["requirements"])

    def script(system_instruction: str, prompt: str) -> str:
        if "orchestrator_agent" in system_instruction:
            return json.dumps(plan)
        if system_instruction == TEST_WRITER_SYSTEM:
            return _write_suite_reply(_suite_source(fix_test_bug=True))
        if "TASK_ID: T1" in prompt:
            return json.dumps({
                "files": [
                    {
                        "path": "score_board/__init__.py",
                        "content": (
                            "# Generated by SWE 119 AI Coder (run e2e, task T1, coding_agent_1)\n"
                            "from .core import clamp_score, summary_label, top_scores\n"
                        ),
                    },
                    {
                        "path": "score_board/core.py",
                        "content": _core_py_source(fix_clamp_high=True, fix_top_order=True),
                    },
                ],
                "notes": "Implemented T1.",
            })
        return json.dumps({
            "files": [
                {
                    "path": "score_board/__main__.py",
                    "content": (
                        "# Generated by SWE 119 AI Coder (run e2e, task T2, coding_agent_2)\n"
                        "from .core import summary_label\nprint(summary_label([1, 2]))\n"
                    ),
                },
                {
                    "path": "example.py",
                    "content": (
                        "# Generated by SWE 119 AI Coder (run e2e, task T2, coding_agent_2)\n"
                        "from score_board.core import clamp_score, summary_label, top_scores\n"
                        "print('ScoreBoard OK:', clamp_score(50), top_scores([3, 9, 1], 2), summary_label([3, 9]))\n"
                    ),
                },
                {"path": "README.md", "content": "# Score Board\n"},
                {"path": "requirements.txt", "content": "pytest\n"},
            ],
            "notes": "Implemented T2.",
        })

    transport = FakeTransport(
        script,
        usage=(12, 8, 20),
        key_labels={k: lbl for lbl, k in _FAKE_KEYS},
    )
    coordinator = Coordinator(settings, transport=transport)
    run_res = coordinator.generate_sync(
        brief, [{"name": "brief.md", "type": "md", "chars": len(brief), "error": None}]
    )

    assert run_res.state == "succeeded"
    assert run_res.failed_stage is None
    assert run_res.pass_rate == pytest.approx(1.0)
    assert run_res.usage == {"gemini-4-hydrogen": {"numApiCalls": 4, "totalTokens": 80}}

    # Replay the FakeTransport-generated run via scripts/run_project.py without API keys.
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_project.py"
    proc = subprocess.run(
        [sys.executable, str(script_path), run_res.run_id, "--runs-dir", str(settings.runs_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ScoreBoard OK:" in proc.stdout
    assert "Passed    : 10" in proc.stdout
