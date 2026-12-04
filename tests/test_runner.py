# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_runner.py — Exercise generated projects in real child processes.
"""Offline tests for project integration checks, execution, and replay."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from ai_coder import runner
from ai_coder.config import Settings
from ai_coder.runner import count_tests, integration_check, run_example, run_project, run_tests
from scripts import run_project as replay_cli


def test_run_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the working directory and key removal."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-primary")
    monkeypatch.setenv("DEEPSEEK_API_KEY_BACKUP", "dummy-backup")
    (tmp_path / "fixture.txt").write_text("example works ☀️", encoding="utf-8")
    (tmp_path / "example.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "assert 'DEEPSEEK_API_KEY' not in os.environ\n"
        "assert 'DEEPSEEK_API_KEY_BACKUP' not in os.environ\n"
        "print(Path('fixture.txt').read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )

    result = run_example(tmp_path, timeout_s=5)

    assert result.cmd == [sys.executable, "example.py"]
    assert result.exit_code == 0
    assert result.stdout.strip() == "example works ☀️"
    assert result.stderr == ""
    assert not result.timed_out


def test_run_example_failure(tmp_path: Path) -> None:
    """Check that the runner reports errors."""
    (tmp_path / "example.py").write_text(
        "raise RuntimeError('example broke')\n", encoding="utf-8"
    )

    result = run_example(tmp_path, timeout_s=5)

    assert result.exit_code != 0
    assert "RuntimeError: example broke" in result.stderr
    assert not result.timed_out


def test_run_example_timeout(tmp_path: Path) -> None:
    """Check timeout and partial output."""
    (tmp_path / "example.py").write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "print('starting example', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    result = run_example(tmp_path, timeout_s=1)

    assert result.exit_code == 124
    assert result.timed_out
    assert "starting example" in result.stdout
    assert result.duration_s < 10


@pytest.fixture
def sample_project(tmp_path: Path) -> Path:
    """Create a small importable package, an example, and ten parametrized cases."""
    project = tmp_path / "project"
    package = project / "sample"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("LIMIT = 8\n", encoding="utf-8")
    (package / "__main__.py").write_text("", encoding="utf-8")
    (project / "example.py").write_text("from sample import LIMIT\nprint(LIMIT)\n", encoding="utf-8")
    (project / "README.md").write_text("Sample project\n", encoding="utf-8")
    (project / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    tests = project / "tests"
    tests.mkdir()
    (tests / "test_limit.py").write_text(
        "import pytest\nfrom sample import LIMIT\n"
        "class TestLimit:\n"
        "    @pytest.mark.parametrize('value', range(10))\n"
        "    def test_limit(self, value):\n        assert value < LIMIT\n",
        encoding="utf-8",
    )
    return project


def test_replay_and_collection(sample_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count real cases and retain triage-ready failure IDs and evidence in both reports."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "parent-test-only")
    run_dir = sample_project.parent
    settings = Settings("offline", (), run_dir.parent, run_dir.parent)
    (sample_project / "tests/conftest.py").write_text(
        "import os\nprint(sorted(os.environ))\nassert 'DEEPSEEK_API_KEY' not in os.environ\n",
        encoding="utf-8",
    )
    assert count_tests(sample_project) == 10
    result = run_project(run_dir, settings)
    summary = result.summary
    assert (summary.collected, summary.passed, summary.failed, summary.errors, summary.skipped) == (10, 8, 2, 0, 0)
    assert summary.pass_rate == 0.8
    assert [f["test_id"] for f in summary.failures] == [
        f"tests/test_limit.py::TestLimit::test_limit[{value}]" for value in (8, 9)
    ]
    assert all(f["kind"] == "failure" and "assert" in f["traceback"] for f in summary.failures)
    assert result.exit_code == result.tests.exit_code != 0
    assert (run_dir / "reports/junit_final.xml").is_file()
    saved = json.loads((run_dir / "execution_output.json").read_text(encoding="utf-8"))
    assert result.meets_threshold
    assert saved == asdict(result)
    report = (run_dir / "execution_output.txt").read_text(encoding="utf-8")
    assert summary.failures[0]["test_id"] in report
    assert "80%" in report or "80.0%" in report


def test_replay_exit_code_and_skips(sample_project: Path) -> None:
    """A skipped suite changes the pass rate, and either failing command sets the exit code."""
    run_dir = sample_project.parent
    settings = Settings("offline", (), run_dir.parent, run_dir.parent)
    (sample_project / "tests/test_limit.py").write_text(
        "import pytest\ndef test_skipped():\n    pytest.skip('no record')\n", encoding="utf-8"
    )
    first = run_project(run_dir, settings, save=False)
    assert first.exit_code == 0
    assert (first.summary.collected, first.summary.skipped, first.summary.pass_rate) == (1, 1, 0.0)
    assert not (run_dir / "execution_output.json").exists()
    (sample_project / "example.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
    second = run_project(run_dir, settings)
    assert second.exit_code != 0 and second.tests.exit_code == 0
    assert not json.loads((run_dir / "execution_output.json").read_text(encoding="utf-8"))["meets_threshold"]


def test_project_release_script_runs_after_application_tests(
    sample_project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Replay runs the release command with no provider key and honors its failure."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-only")
    run_dir = sample_project.parent
    settings = Settings("offline", (), run_dir.parent, run_dir.parent)
    (sample_project / "sample/__init__.py").write_text("LIMIT = 10\n", encoding="utf-8")
    (sample_project / "tests/conftest.py").write_text(
        "from pathlib import Path\n"
        "def pytest_sessionfinish(session, exitstatus):\n"
        "    Path('app_test_exit.txt').write_text(str(exitstatus), encoding='utf-8')\n",
        encoding="utf-8",
    )
    release_script = sample_project / "scripts/run_all_tests.py"
    release_script.parent.mkdir()
    release_script.write_text(
        "import os\nfrom pathlib import Path\n"
        "assert Path('app_test_exit.txt').read_text(encoding='utf-8') == '0'\n"
        "assert 'DEEPSEEK_API_KEY' not in os.environ\n"
        "print('Fixture profile failed')\nraise SystemExit(23)\n",
        encoding="utf-8",
    )
    result = run_project(run_dir, settings)
    assert result.summary.passed == 10
    assert result.exit_code == 23
    assert not result.meets_threshold
    report = json.loads((run_dir / "execution_output.json").read_text(encoding="utf-8"))
    assert report["release_check"]["stdout"].strip() == "Fixture profile failed"


def test_collection_error_and_missing_xml(sample_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Account for imports that fail collection and discard an obsolete report on replay."""
    test_path = sample_project / "tests/test_limit.py"
    test_path.write_text("raise ValueError('collection broke')\n", encoding="utf-8")
    junit = sample_project.parent / "reports/junit.xml"
    _, collected = run_tests(sample_project, junit, 20)
    assert (collected.collected, collected.errors, collected.pass_rate) == (1, 1, 0.0)
    failure, = collected.failures
    assert failure["test_id"].split("::")[0] == "tests/test_limit.py"
    assert failure["kind"] == "error" and "collection broke" in failure["traceback"]

    def missing_report(cmd: list[str], cwd: Path, timeout_s: int) -> runner.CommandResult:
        """Simulate pytest terminating after printing its counts but before publishing XML."""
        return runner.CommandResult(cmd, 1, "2 failed, 5 passed, 1 skipped, 1 error in 0.02s\n", "", 0.1, False)

    monkeypatch.setattr(runner, "run_command", missing_report)
    command, fallback = run_tests(sample_project, junit, 20)
    assert (fallback.collected, fallback.passed, fallback.failed, fallback.errors, fallback.skipped) == (9, 5, 2, 1, 1)
    assert fallback.pass_rate == 5 / 9
    assert not runner.valid_suite(command, fallback, 8, [])


def test_integration_checks_planned_files(sample_project: Path) -> None:
    """Verify all three commands and report a planned fixture that has no file."""
    run_dir = sample_project.parent
    settings = Settings("offline", (), run_dir.parent, run_dir.parent)
    check = integration_check(sample_project, "sample", settings)
    assert check["ok"] and not check["missing_files"]
    assert all(check[key]["exit_code"] == 0 for key in ("compile", "import", "example"))
    # A same-size repair within the original timestamp tick must be visible on the next replay.
    source = sample_project / "sample/__init__.py"
    previous = source.stat()
    source.write_text("LIMIT = 9\n", encoding="utf-8")
    os.utime(source, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert run_example(sample_project, 5).stdout.strip() == "9"
    (run_dir / "build_plan.json").write_text(json.dumps({
        "package": "sample", "external_services": [{"fixture": "fixtures/items.json"}],
    }), encoding="utf-8")
    check = integration_check(sample_project, "sample", settings)
    assert not check["ok"] and check["missing_files"] == ["fixtures/items.json"]


def test_cli_no_save_and_missing_run(
    sample_project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Replay through the CLI without keys or report changes, and discover IDs on an error."""
    run_dir = sample_project.parent

    def offline_settings(require_keys: bool) -> Settings:
        """Enforce the key-free replay contract on a temporary runs directory."""
        assert not require_keys
        return Settings("offline", (), run_dir.parent, run_dir.parent)

    monkeypatch.setattr(replay_cli, "load_settings", offline_settings)
    monkeypatch.setattr(sys, "argv", ["run_project.py", run_dir.name, "--no-save"])
    assert replay_cli.main() == 1
    report = capsys.readouterr().out
    assert "Example (exit 0)\n8" in report
    assert "80.0%" in report and "threshold met: yes" in report
    assert "tests/test_limit.py::TestLimit::test_limit[8]" in report
    assert not (run_dir / "reports/junit_final.xml").exists()
    assert not (run_dir / "execution_output.txt").exists()
    monkeypatch.setattr(sys, "argv", ["run_project.py", "missing-run"])
    with pytest.raises(SystemExit) as exc:
        replay_cli.main()
    assert exc.value.code != 0
    error = capsys.readouterr().err
    assert "missing-run" in error and run_dir.name in error


def test_replay_enforces_minimum_test_count(sample_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A passing but undersized suite exits successfully and misses the release threshold."""
    run_dir = sample_project.parent
    settings = Settings("offline", (), run_dir.parent, run_dir.parent)
    (sample_project / "tests/test_limit.py").write_text(
        "from sample import LIMIT\ndef test_limit():\n    assert LIMIT == 8\n",
        encoding="utf-8",
    )
    replay = run_project(run_dir, settings)
    assert replay.exit_code == 0 and replay.summary.pass_rate == 1.0
    monkeypatch.setattr(replay_cli, "load_settings", lambda require_keys: settings)
    monkeypatch.setattr(sys, "argv", ["run_project.py", run_dir.name, "--no-save"])
    assert replay_cli.main() == 1
    assert not json.loads((run_dir / "execution_output.json").read_text(encoding="utf-8"))["meets_threshold"]
    assert "threshold met: no" in (run_dir / "execution_output.txt").read_text(encoding="utf-8")


def test_triage_gets_both_failure_and_teardown_evidence(sample_project: Path) -> None:
    """Pytest can emit two JUnit entries for the same failing test."""
    (sample_project / "tests/test_limit.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', range(8))\n"
        "def test_in_range(value):\n    assert value < 8\n"
        "@pytest.fixture\ndef value():\n    yield 3\n"
        "    raise ValueError('teardown broke')\n"
        "def test_value(value):\n    assert value == 99\n",
        encoding="utf-8",
    )
    command, summary = run_tests(sample_project, sample_project.parent / "reports/junit.xml", 20)
    assert (summary.collected, summary.passed, summary.failed, summary.errors) == (9, 8, 0, 1)
    assert not runner.valid_suite(command, summary, 10, [])
    evidence, = summary.failures
    assert evidence["test_id"] == "tests/test_limit.py::test_value"
    assert evidence["kind"] == "error"
    assert "assert 3 == 99" in evidence["traceback"]
    assert "teardown broke" in evidence["traceback"]
