# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_runner.py — Offline unit tests for runner, CLI replay, and AST code inspection.
"""Verify subprocess credential scrubbing, timeouts, JUnit XML parsing, and static test auditing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_coder.code_inspect import audit_tests, extract_public_interface, interface_drift
from ai_coder.config import Settings
from ai_coder.run_store import RunStore
from ai_coder.runner import (
    count_tests,
    integration_check,
    run_example,
    run_project,
)


def _make_settings(tmp_path: Path) -> Settings:
    """Create isolated test Settings with runs_dir inside pytest's tmp_path."""
    return Settings(
        model_id="gemini-4-hydrogen",
        api_keys=(("student_1", "fake-secret-key-1"),),
        repo_root=Path(__file__).resolve().parents[1],
        runs_dir=tmp_path / "runs",
        example_timeout_s=10,
        pytest_timeout_s=30,
    )


def _populate_tiny_project(
    project_dir: Path,
    *,
    failing_count: int = 2,
    example_fails: bool = False,
) -> None:
    """Create a minimal generated package with example.py and 10 pytest cases."""
    pkg_dir = project_dir / "tiny_calc"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    tests_dir = project_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)

    (pkg_dir / "__init__.py").write_text(
        "from .ops import add, clamp\n__all__ = ['add', 'clamp']\n",
        encoding="utf-8",
    )
    (pkg_dir / "__main__.py").write_text(
        "from .ops import add\nprint(add(2, 3))\n",
        encoding="utf-8",
    )
    (pkg_dir / "ops.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def clamp(val: int, low: int = 0, high: int = 10) -> int:\n"
        "    if low > high:\n"
        "        raise ValueError('low must be <= high')\n"
        "    return max(low, min(high, val))\n",
        encoding="utf-8",
    )

    if example_fails:
        (project_dir / "example.py").write_text(
            "raise RuntimeError('example crashed deliberately')\n",
            encoding="utf-8",
        )
    else:
        (project_dir / "example.py").write_text(
            "from tiny_calc import add, clamp\n"
            "print('sum=', add(4, 6), 'clamped=', clamp(99, 0, 10))\n",
            encoding="utf-8",
        )

    (project_dir / "README.md").write_text("# Tiny Calc\n", encoding="utf-8")
    (project_dir / "requirements.txt").write_text("pytest\n", encoding="utf-8")

    # Build 10 tests: case 0 prints os.environ keys and verifies GEMINI_API_KEY_STUDENT_1 is absent.
    test_lines = [
        "import os",
        "import pytest",
        "from tiny_calc import add, clamp",
        "",
        "def test_case_01_env_scrubbed():",
        '    """REQ-01: child env must never expose model credentials."""',
        "    env_keys = sorted(os.environ.keys())",
        "    print('CHILD_ENV_KEYS:', ','.join(env_keys))",
        "    assert 'GEMINI_API_KEY_STUDENT_1' not in env_keys",
        "    assert add(1, 1) == 2",
        "",
    ]
    for idx in range(2, 11):
        should_fail = idx > (10 - failing_count)
        expected = 999 if should_fail else idx + 1
        test_lines.extend([
            f"def test_case_{idx:02d}():",
            f'    """REQ-01: arithmetic check {idx}."""',
            f"    assert add({idx}, 1) == {expected}",
            "",
        ])

    (tests_dir / "test_ops.py").write_text("\n".join(test_lines), encoding="utf-8")


def test_runner_summary_counts_pass_rate_and_credential_scrubbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """10 tests with 8 passing yield pass_rate=0.8 and strip GEMINI_API_KEY_STUDENT_1."""
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_1", "top-secret-student-1-key")
    monkeypatch.setenv("GOOGLE_API_KEY", "top-secret-google-key")

    settings = _make_settings(tmp_path)
    store = RunStore.create(settings.runs_dir, "Tiny calc brief", [])
    _populate_tiny_project(store.project_dir, failing_count=2, example_fails=False)

    assert count_tests(store.project_dir) == 10

    exec_res = run_project(store.run_dir, settings, save=True)
    assert exec_res.example.exit_code == 0
    assert "sum= 10" in exec_res.example.stdout
    assert exec_res.summary.collected == 10
    assert exec_res.summary.passed == 8
    assert exec_res.summary.failed == 2
    assert exec_res.summary.errors == 0
    assert exec_res.summary.skipped == 0
    assert exec_res.summary.pass_rate == pytest.approx(0.8)
    assert len(exec_res.summary.failures) == 2
    # pytest exits nonzero when 2 tests fail, so overall exit_code is nonzero while meets_threshold is True.
    assert exec_res.exit_code != 0

    saved = store.read_json("execution_output.json")
    assert saved["meets_threshold"] is True
    assert saved["summary"]["passed"] == 8
    assert saved["summary"]["collected"] == 10
    assert store.exists("execution_output.txt")


def test_runner_timeout_kills_process_tree_with_partial_output(tmp_path: Path) -> None:
    """A hanging child and grandchild process time out cleanly with exit_code=124 and partial stdout."""
    (tmp_path / "example.py").write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print('starting example before hang', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    result = run_example(tmp_path, timeout_s=1)
    assert result.timed_out is True
    assert result.exit_code == 124
    assert "starting example before hang" in result.stdout
    assert result.duration_s < 10


def test_runner_nonzero_exit_when_example_fails(tmp_path: Path) -> None:
    """run_project returns a nonzero exit_code when example.py fails even if all 10 tests pass."""
    settings = _make_settings(tmp_path)
    store = RunStore.create(settings.runs_dir, "Tiny calc brief", [])
    _populate_tiny_project(store.project_dir, failing_count=0, example_fails=True)

    exec_res = run_project(store.run_dir, settings, save=True)
    assert exec_res.summary.passed == 10
    assert exec_res.tests.exit_code == 0
    assert exec_res.example.exit_code != 0
    assert "example crashed deliberately" in exec_res.example.stderr
    assert exec_res.exit_code != 0


def test_integration_check_and_code_inspect_audit(tmp_path: Path) -> None:
    """Verify integration_check, extract_public_interface, interface_drift, and audit_tests."""
    settings = _make_settings(tmp_path)
    store = RunStore.create(settings.runs_dir, "Tiny calc brief", [])
    _populate_tiny_project(store.project_dir, failing_count=0, example_fails=False)

    check = integration_check(store.project_dir, "tiny_calc", settings)
    assert check["ok"] is True
    assert check["missing_files"] == []
    assert audit_tests(store.project_dir) == []

    implemented = extract_public_interface(store.project_dir, "tiny_calc")
    names = {(item["module"], item["name"], item["kind"]) for item in implemented}
    assert ("tiny_calc/ops.py", "add", "function") in names
    assert ("tiny_calc/ops.py", "clamp", "function") in names

    plan = {
        "public_interface": [
            {
                "module": "tiny_calc/ops.py",
                "name": "add",
                "kind": "function",
                "signature": "def add(a: int, b: int) -> int",
            },
            {
                "module": "tiny_calc/ops.py",
                "name": "clamp",
                "kind": "function",
                "signature": "def clamp(value: int, low: int = 0, high: int = 10) -> int",
            },
            {
                "module": "tiny_calc/ops.py",
                "name": "missing_fn",
                "kind": "function",
                "signature": "def missing_fn(x: int) -> int",
            },
        ]
    }
    drifts = interface_drift(plan, implemented)
    assert any("Parameter mismatch for 'clamp'" in d for d in drifts)
    assert any("Missing function 'missing_fn'" in d for d in drifts)

    # Write a test file exercising all static audit rules.
    bad_test_path = store.project_dir / "tests" / "test_bad_patterns.py"
    bad_test_path.write_text(
        "import pytest\n"
        "import requests\n"
        "import socket\n"
        "import time\n\n"
        "def test_no_assert():\n"
        "    x = 1 + 1\n\n"
        "def test_tautology_true():\n"
        "    assert True\n\n"
        "def test_self_eq():\n"
        "    val = 42\n"
        "    assert val == val\n\n"
        "@pytest.mark.skip(reason='lazy')\n"
        "def test_skipped():\n"
        "    assert 2 + 2 == 4\n\n"
        "def test_long_sleep_and_bare_except():\n"
        "    time.sleep(2)\n"
        "    try:\n"
        "        assert 1 + 2 == 3\n"
        "    except:\n"
        "        pass\n",
        encoding="utf-8",
    )
    problems = audit_tests(store.project_dir)
    problem_texts = "\n".join(f"{p['test']}: {p['problem']}" for p in problems)
    assert "requests" in problem_texts
    assert "socket" in problem_texts
    assert "test_no_assert" in problem_texts
    assert "test_tautology_true" in problem_texts
    assert "test_self_eq" in problem_texts
    assert "skip" in problem_texts.lower()
    assert "time.sleep" in problem_texts
    assert "Bare 'except:'" in problem_texts


def test_run_project_cli_script(tmp_path: Path) -> None:
    """Verify scripts/run_project.py replays a saved run and lists runs when missing."""
    settings = _make_settings(tmp_path)
    store = RunStore.create(settings.runs_dir, "Tiny calc brief", [])
    _populate_tiny_project(store.project_dir, failing_count=0, example_fails=False)

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_project.py"

    ok_proc = subprocess.run(
        [sys.executable, str(script_path), store.run_id, "--runs-dir", str(settings.runs_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert "Passed    : 10" in ok_proc.stdout
    assert "MET" in ok_proc.stdout

    missing_proc = subprocess.run(
        [sys.executable, str(script_path), "20260101-000000-deadbe", "--runs-dir", str(settings.runs_dir)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert missing_proc.returncode != 0
    assert store.run_id in missing_proc.stderr
