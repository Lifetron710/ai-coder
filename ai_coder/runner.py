# Author: Helin Yin | Student ID: 96091720

import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from ai_coder.config import scrubbed_env


@dataclass
class CommandResult:
    """Store the command result."""

    cmd: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool


def _limit_output(output: str) -> str:
    """Limit output to 200 KB."""
    data = output.encode("utf-8")
    marker = b"\n[output truncated]\n"
    if len(data) > 200_000:
        data = data[: 200_000 - len(marker)] + marker
    return data.decode("utf-8", errors="ignore")


def _stop_process_group(process: subprocess.Popen) -> None:
    """Stop the command and its child processes."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_command(cmd: list[str], cwd: Path, timeout_s: int) -> CommandResult:
    """Run a command and save its output."""
    start = monotonic()
    group = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )

    try:
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=scrubbed_env(),  # Remove model keys.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **group,
        )
    except OSError as error:
        return CommandResult(cmd, 1, "", str(error), monotonic() - start, False)

    timed_out = False
    with process:
        try:
            stdout, stderr = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _stop_process_group(process)
            stdout, stderr = process.communicate()

    return CommandResult(
        cmd=cmd,
        exit_code=124 if timed_out else process.returncode,
        stdout=_limit_output(stdout),
        stderr=_limit_output(stderr),
        duration_s=monotonic() - start,
        timed_out=timed_out,
    )


def run_example(project_dir: Path, timeout_s: int) -> CommandResult:
    """Run the generated example."""
    return run_command([sys.executable, "example.py"], project_dir, timeout_s)
