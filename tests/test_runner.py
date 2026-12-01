# Author: Helin Yin | Student ID: 96091720

import sys
from pathlib import Path

import pytest

from ai_coder.runner import run_example


def test_run_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the working directory and key removal."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-primary")
    monkeypatch.setenv("GEMINI_API_KEY_BACKUP", "dummy-backup")
    (tmp_path / "fixture.txt").write_text("example works", encoding="utf-8")
    (tmp_path / "example.py").write_text(
        "import os\n"
        "from pathlib import Path\n"
        "assert 'GEMINI_API_KEY' not in os.environ\n"
        "assert 'GEMINI_API_KEY_BACKUP' not in os.environ\n"
        "print(Path('fixture.txt').read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )

    result = run_example(tmp_path, timeout_s=5)

    assert result.cmd == [sys.executable, "example.py"]
    assert result.exit_code == 0
    assert result.stdout.strip() == "example works"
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
