# Author: Nanfang Yang | Student ID: 14544976
"""Exercise the real MCP and test-fix pipeline with a self-contained offline fixture."""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai_coder.agents.prompts import CODING_FIX_SYSTEM, CODING_SYSTEM, ORCHESTRATOR_SYSTEM
from ai_coder.agents.testing_prompts import TEST_WRITER_SYSTEM, TRIAGE_SYSTEM
from ai_coder.config import Settings
from ai_coder.coordinator import Coordinator
from ai_coder.gui_helpers import load_run_view, worker_table, zip_project
from ai_coder.runner import run_project
from tests.fakes import FakeTransport

FAKE_MODEL_NOTICE = "FAKE MODEL — for pipeline verification only, never use for demo/report numbers"

CHECKS = (
    ("test_01_clamp_middle", 1, "assert clamp_score(42) == 42"),
    ("test_02_clamp_below_low", 1, "assert clamp_score(-5) == 0"),
    ("test_03_clamp_above_high", 1, "assert clamp_score(150) == 100"),
    ("test_04_clamp_invalid_bounds", 1, "with pytest.raises(ValueError):\n        clamp_score(10, 50, 20)"),
    ("test_05_top_scores_descending", 2, "assert top_scores([10, 90, 40, 70], 2) == [90, 70]"),
    ("test_06_top_scores_single", 2, "assert top_scores([55], 1) == [55]"),
    ("test_07_top_scores_invalid_k", 2, "with pytest.raises(ValueError):\n        top_scores([1], 0)"),
    ("test_08_summary_empty", 3, "assert summary_label([]) == 'empty'"),
    ("test_09_summary_single", 3, "assert summary_label([88]) == 'count=1,max=88'"),
    ("test_10_summary_multiple", 3, "assert summary_label([10, 25]) == 'count=2,max=25'"),
    ("test_11_clamp_equal_bounds", 1, "assert clamp_score(12, 40, 40) == 40"),
    ("test_12_top_scores_empty", 2, "assert top_scores([], 3) == []"),
)
RULES = (
    ("clamp_score", "def clamp_score(value: int, low: int = 0, high: int = 100) -> int:",
     "Clamp the score into the inclusive range. Raise ValueError for reversed bounds.", ["ValueError"]),
    ("top_scores", "def top_scores(scores: list[int], k: int = 3) -> list[int]:",
     "Return the highest k scores in descending order. Raise ValueError if k is below 1.", ["ValueError"]),
    ("summary_label", "def summary_label(scores: list[int]) -> str:",
     "Report count=<n>,max=<m> for a nonempty list and empty for an empty list.", []),
)

VERDICTS = {
    "test_03_clamp_above_high": (
        "APP_BUG", "REQ-01", "clamp_score", "100", "99", "The upper bound is inclusive.",
    ),
    "test_05_top_scores_descending": (
        "APP_BUG", "REQ-02", "top_scores", "[90, 70]", "[10, 40]", "Ranking must be descending.",
    ),
    "test_10_summary_multiple": (
        "TEST_BUG", "REQ-03", "", "count=2,max=25", "total=35", "The assertion used the wrong format.",
    ),
}


def _core_source(*, fixed: bool) -> str:
    """Write a fixture module with two deliberate application defects before repair."""
    source = '''def clamp_score(value: int, low: int = 0, high: int = 100) -> int:
    """Clamp a value to an inclusive range."""
    if low > high:
        raise ValueError("invalid range")
    return max(low, min(high, value))


def top_scores(scores: list[int], k: int = 3) -> list[int]:
    """Return the highest k scores."""
    if k < 1:
        raise ValueError("invalid limit")
    return sorted(scores, reverse=True)[:k]


def summary_label(scores: list[int]) -> str:
    """Report count and maximum for a nonempty list."""
    return f"count={len(scores)},max={max(scores)}" if scores else "empty"
'''
    if not fixed:
        source = source.replace("min(high, value)", "min(max(low, high - 1), value)")
        source = source.replace("reverse=True", "reverse=False")
    return source


def _suite_source(*, fixed: bool) -> str:
    """Build 12 independently collected cases with one scripted bad assertion."""
    header = "import pytest\nfrom score_board.core import clamp_score, summary_label, top_scores\n"
    tests = []
    for name, req, assertion in CHECKS:
        if not fixed and name == "test_10_summary_multiple":
            assertion = assertion.replace("count=2,max=25", "total=35")
        tests.append(f'\n\ndef {name}():\n    """Check REQ-{req:02}."""\n    {assertion}\n')
    return header + "".join(tests)


def _fixture() -> tuple[dict, dict]:
    """Provide a valid four-task plan and the matching scripted files."""
    req_ids = ["REQ-01", "REQ-02", "REQ-03"]
    names = [name for name, *_ in RULES]
    files = {
        "T1": {"score_board/__init__.py": "\"\"\"Score Board package.\"\"\"\n",
               "score_board/core.py": _core_source(fixed=False)},
        "T2": {"score_board/__main__.py": "from .core import summary_label\nprint(summary_label([1, 2]))\n"},
        "T3": {"README.md": "# Score Board\nRun `python example.py` or `python -m pytest tests`.\n",
               "requirements.txt": "pytest\n"},
        "T4": {"example.py": "from score_board.core import summary_label\nprint(summary_label([3, 9]))\n"},
    }
    tasks = []
    titles = ("Implement score operations", "Add the CLI", "Document and declare dependencies", "Integrate the example")
    for task_id, title in zip(files, titles, strict=True):
        tasks.append({
            "id": task_id, "title": title, "description": title,
            "files": list(files[task_id]), "depends_on": ["T1", "T2", "T3"] if task_id == "T4" else [],
            "interface_items": names if task_id == "T1" else [], "req_ids": req_ids,
            "acceptance": ["The assigned files support a deterministic offline run."],
        })
    plan = {
        "project_name": "Score Board", "package": "score_board",
        "summary": "Clamp scores, rank the top entries, and display a score summary.",
        "requirements": [
            {"id": req, "text": rule[2], "source_quote": rule[2], "priority": "must"}
            for req, rule in zip(req_ids, RULES, strict=True)
        ],
        "assumptions": [{"id": "ASM-01", "text": "Scores are integers.", "req_ids": req_ids}],
        "edge_cases": [{"id": "EDGE-01", "text": "Upper and lower bounds are equal.",
                        "expected_behavior": "Return the shared bound.", "req_ids": ["REQ-01"]}],
        "io_formats": [{"name": "Scores", "description": "Integer scores", "example": "[10, 90]"}],
        "public_interface": [
            {"module": "score_board/core.py", "kind": "function", "name": name, "signature": signature,
             "behavior": behavior, "raises": raises, "req_ids": [req]}
            for req, (name, signature, behavior, raises) in zip(req_ids, RULES, strict=True)
        ],
        "external_services": [], "entry_point": {"module": "score_board/__main__.py",
                                                  "launch_command": "python -m score_board"},
        "dependencies": ["pytest"], "tasks": tasks, "test_strategy": {"target_count": 12, "focus": req_ids},
    }
    return plan, files


def _files_payload(files: dict[str, str]) -> list[dict]:
    """Format scripted files using the agents' JSON response envelopes."""
    return [{"path": path, "content": text} for path, text in files.items()]


def _router(plan: dict, task_files: dict, calls: list[str]):
    """Build a prompt router that is safe under parallel worker scheduling."""
    requirements = {req["id"]: req["source_quote"] for req in plan["requirements"]}
    suite = _suite_source(fixed=False)

    def reply(system_instruction: str, prompt: str) -> str:
        """Return the planned response for an upstream agent and record the request."""
        calls.append(system_instruction)
        if system_instruction == ORCHESTRATOR_SYSTEM:
            return json.dumps(plan)
        if system_instruction == CODING_SYSTEM:
            task_id = re.search(r"^TASK_ID:\s*(\S+)", prompt, re.MULTILINE).group(1)
            return json.dumps({"files": _files_payload(task_files[task_id])})
        if system_instruction == TEST_WRITER_SYSTEM:
            return json.dumps({
                "files": _files_payload({"tests/test_core.py": suite}),
                "test_plan": [{"test_id": f"tests/test_core.py::{name}", "req_ids": [f"REQ-{num:02}"],
                               "derivation": "Expected output comes from the brief."}
                              for name, num, _ in CHECKS],
            })
        if system_instruction == TRIAGE_SYSTEM:
            verdicts = []
            for name, (classification, req, symbol, expected, actual, report) in VERDICTS.items():
                verdicts.append({
                    "test_id": f"tests/test_core.py::{name}", "classification": classification,
                    "confidence": 0.99, "req_ids": [req], "requirement_quote": requirements[req],
                    "derivation": report, "expected": expected, "actual": actual,
                    "target_file": "score_board/core.py" if symbol else "", "target_symbol": symbol,
                    "bug_report": report,
                })
            return json.dumps({
                "verdicts": verdicts, "summary": "Two application defects and one incorrect assertion.",
                "test_file_updates": _files_payload({
                    "tests/test_core.py": _suite_source(fixed=True),
                }),
            })
        if system_instruction == CODING_FIX_SYSTEM:
            return json.dumps({
                "files": _files_payload({
                    "score_board/core.py": _core_source(fixed=True),
                }),
                "disputes": [],
            })
        raise AssertionError("Unexpected agent prompt in offline smoke test")

    return reply


def fixture_run(root: Path) -> tuple:
    """Build the isolated settings, router, and inputs for CLI or GUI verification."""
    plan, files = _fixture()
    settings = Settings(
        repo_root=ROOT, runs_dir=root / "runs", model_id="fake-model", target_tests=12,
        api_keys=(("fixture-a", "offline-a"), ("fixture-b", "offline-b")),
    )
    brief = "\n".join(req["source_quote"] for req in plan["requirements"])
    manifest = [{"name": "offline-score-board.md", "type": "md", "chars": len(brief), "error": None}]
    calls = []
    transport = FakeTransport(_router(plan, files, calls), usage=(12, 8, 20),
                              key_labels={key: label for label, key in settings.api_keys})
    return settings, transport, brief, manifest, calls


def verify_run(settings, result, calls: list[str], events: list) -> dict:
    """Verify saved outputs, progress, real pytest replay, and the generated ZIP."""
    assert result.state == "succeeded", f"{result.state}: {result.message}"
    assert result.best_attempt == 1
    assert calls.count(CODING_SYSTEM) == 4
    assert calls.count(TRIAGE_SYSTEM) == calls.count(CODING_FIX_SYSTEM) == 1
    run_dir = settings.runs_dir / result.run_id
    view = load_run_view(run_dir)
    assert not view["errors"], view["errors"]
    history = view["loop"]["history"]
    assert [(row["passed"], row["collected"]) for row in history] == [(9, 12), (12, 12)]
    assert view["test_plan"]["tests"] and view["triage"]["verdicts"]
    assert len(view["assignments"]["tasks"]) == 4
    assert view["logs"]["mcp_audit.jsonl"] and view["logs"]["run_log.jsonl"]
    assert worker_table(events)
    assert {"integration", "orchestrator", "test_loop", "finalize"} <= {event.stage for event in events}
    report = {"fake-model": {"numApiCalls": len(calls), "totalTokens": len(calls) * 20}}
    assert json.loads(view["usage_file"]) == report == result.usage
    by_key = view["usage"]["keys"]
    assert by_key and set(by_key) <= {label for label, _ in settings.api_keys}
    assert {field: sum(total[field] for total in by_key.values())
            for field in report["fake-model"]} == report["fake-model"]
    assert view["execution"]["summary"]["passed"] == 12
    execution = run_project(run_dir, settings, save=True)
    assert execution.exit_code == 0 and execution.summary.passed == 12
    with ZipFile(io.BytesIO(zip_project(run_dir / "project"))) as bundle:
        assert bundle.testzip() is None
        assert {"tests/test_core.py", "example.py", "README.md"} <= set(bundle.namelist())
    return view


def main() -> None:
    """Run the offline fixture and clean its temporary directory unless --keep is set."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="Keep the temporary fake-model artifacts.")
    args = parser.parse_args()
    root = Path(tempfile.mkdtemp(prefix="ai-coder-fake-")) if args.keep else None
    print(FAKE_MODEL_NOTICE, flush=True)
    with nullcontext(root) if root else tempfile.TemporaryDirectory(prefix="ai-coder-fake-") as directory:
        settings, transport, brief, manifest, calls = fixture_run(Path(directory))
        events = []
        result = Coordinator(settings, progress=events.append, transport=transport).generate_sync(brief, manifest)
        verify_run(settings, result, calls, events)
        print(f"PASS: {result.run_id}, pytest 9/12 → 12/12, saved reports and ZIP verified.")
        if args.keep:
            print(f"Fake-model artifacts: {settings.runs_dir / result.run_id}")


if __name__ == "__main__":
    main()
