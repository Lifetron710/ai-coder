# Author: <STUDENT_3_NAME> | Student ID: <STUDENT_3_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_testing_agent.py — Verify the tester's MCP handoffs and repair evidence.
"""Exercise test generation and failure classification offline through real MCP."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from ai_coder.config import Settings
from ai_coder.llm_client import InstrumentedLLMClient
from ai_coder.mcp_client import ArtifactClient
from ai_coder.run_store import RunStore
from ai_coder.runner import TestSummary as Summary
from ai_coder.usage import UsageTracker
from tests.fakes import FakeTransport


def test_tester_repairs_syntax_extends_plan_and_screens_triage_edits(tmp_path: Path) -> None:
    """Retain test evidence, existing test-plan entries and original files on rejection."""
    from ai_coder.agents.testing_agent import TestingAgent

    settings = Settings("offline", (("primary", "test-key"),), Path.cwd(), tmp_path)
    store = RunStore.create(tmp_path, "Return twice the supplied integer.", [])
    plan = {"package": "demo", "requirements": [
        {"id": "REQ-01", "text": "Return twice the supplied integer."}]}
    store.write_json("build_plan.json", plan)
    store.write_text("project/demo/core.py", "def twice(x): return x\n")
    store.write_text("project/tests/test_unrelated.py", "SENTINEL_UNRELATED = 2\n")
    first = "tests/test_first.py"
    second = "tests/test_second.py"
    test_id = first + "::test_twice[positive]"
    valid = ('import pytest\nfrom demo.core import twice\n'
             '@pytest.mark.parametrize("n", [2], ids=["positive"])\n'
             'def test_twice(n):\n    """REQ-01"""\n    assert twice(n) == n * 2\n')
    added = 'from demo.core import twice\ndef test_zero():\n    """REQ-01"""\n    assert twice(0) == 0\n'
    def suite(path: str, source: str, node_id: str) -> dict:
        """Return one incremental test-plan entry alongside the complete module source."""
        return {"files": [{"path": path, "content": source}], "test_plan": [
            {"test_id": node_id, "req_ids": ["REQ-01"], "derivation": "twice the input"}]}

    verdict = {"test_id": test_id, "classification": "APP_BUG", "confidence": 0.4,
               "req_ids": ["REQ-01"], "requirement_quote": "Return twice the supplied integer.",
               "derivation": "2 * 2 = 4", "expected": "4", "actual": "2",
               "target_file": "demo/core.py", "target_symbol": "twice", "bug_report": "Returns input"}
    fixture = "tests/fixtures/counts.csv"
    triaged = {"summary": "Recompute the expected value", "verdicts": [verdict],
               "test_file_updates": [
                   {"path": first, "content": valid.replace("twice(n) == n * 2", "True")},
                   {"path": second, "content": added + "break\n"},
                   {"path": fixture, "content": "test input,expected output\n2,4\n"},
               ]}
    missing_confidence = {**triaged, "verdicts": [
        {key: value for key, value in verdict.items() if key != "confidence"}]}
    replies = iter([suite(first, "return\n", test_id), suite(first, valid, test_id),
                    suite(second, added, second + "::test_zero"), missing_confidence, triaged,
                    triaged, {"summary": "No failures", "verdicts": [], "test_file_updates": []}])
    prompts: list[str] = []

    def reply(system: str, prompt: str) -> str:
        """Supply model JSON and capture the evidence that actually reaches the model."""
        prompts.append(prompt)
        return json.dumps(next(replies))

    async def exercise() -> dict:
        """Run all three operations on the role-bound MCP connection."""
        llm = InstrumentedLLMClient(settings, UsageTracker(None), transport=FakeTransport(reply))
        async with ArtifactClient(store.run_dir, "testing", "testing_agent") as artifacts:
            agent = TestingAgent("testing_agent", llm, artifacts, settings, store.logger, store.run_id)
            assert await agent.write_suite(plan, []) == [first]
            assert await agent.extend_suite(plan, [], current=1, needed=1, problems=[]) == [second]
            summary = Summary(2, 1, 1, 0, 0, 0.5, [{
                "test_id": test_id, "kind": "failure", "message": "assert 2 == 4",
                "traceback": f'File "{store.project_dir / "demo/core.py"}", line 1, in twice'}])
            report = await agent.triage(plan, [], summary, 1, history=[], disputes=[
                {"test_id": test_id, "reason": "review prior interpretation"}])
            empty = await agent.triage(plan, [], Summary(2, 2, 0, 0, 0, 1.0, []), 2, [], [])
            assert empty["verdicts"] == []
            return report

    report = asyncio.run(exercise())
    assert len(prompts) == 7
    assert "SENTINEL_UNRELATED" not in prompts[0]
    assert "def twice(x)" in prompts[3] and "def test_twice(n)" in prompts[3]
    assert "review prior interpretation" in prompts[3]
    assert "SENTINEL_UNRELATED" not in prompts[3]
    assert report["verdicts"][0]["classification"] == "AMBIGUOUS"
    assert report["applied_updates"] == [{"path": fixture}]
    assert [item["path"] for item in report["rejected_updates"]] == [first, second]
    assert store.read_text("project/" + first) == valid
    assert store.read_text("project/" + second) == added
    assert store.read_text("project/" + fixture) == "test input,expected output\n2,4\n"
    assert store.read_json("reports/triage_attempt_1.json") == report
    traceability = store.read_text("reports/test_plan.json")
    assert test_id in traceability and second + "::test_zero" in traceability
