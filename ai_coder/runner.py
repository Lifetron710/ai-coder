# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/runner.py — Execute generated examples and pytest suites in scrubbed child processes.
"""Shared execution runner used by Coordinator, TestFixLoop, Streamlit GUI, and CLI replay."""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic

from ai_coder.config import Settings, scrubbed_env
from ai_coder.run_store import atomic_write_text, safe_join

_LOGGER = logging.getLogger(__name__)
_MAX_OUTPUT_BYTES = 200_000
_MAX_TRACEBACK_CHARS = 4_096
_TRUNCATION_MARKER = b"\n[output truncated to 200 KB]\n"


@dataclass
class CommandResult:
    """Captured result of one child command run in its isolated process group."""

    cmd: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool


@dataclass
class TestSummary:
    """Structured pytest outcome parsed from JUnit XML or fallback console output."""

    __test__ = False

    collected: int
    passed: int
    failed: int
    errors: int
    skipped: int
    pass_rate: float
    failures: list[dict]


@dataclass
class ExecutionResult:
    """Combined result of running example.py followed by the pytest suite."""

    example: CommandResult
    tests: CommandResult
    summary: TestSummary
    exit_code: int


def _truncate_output(output: str | None) -> str:
    """Truncate captured stdout or stderr to 200 KB UTF-8 with a clear marker."""
    if not output:
        return ""
    encoded = output.encode("utf-8", errors="replace")
    if len(encoded) <= _MAX_OUTPUT_BYTES:
        return output
    budget = _MAX_OUTPUT_BYTES - len(_TRUNCATION_MARKER)
    return encoded[:budget].decode("utf-8", errors="ignore") + _TRUNCATION_MARKER.decode("utf-8")


def _trim_traceback(text: str) -> str:
    """Trim individual failure tracebacks to 4 KB so prompts and reports stay bounded."""
    cleaned = text.strip()
    if len(cleaned) <= _MAX_TRACEBACK_CHARS:
        return cleaned
    marker = "\n...[traceback truncated to 4 KB]..."
    return cleaned[: _MAX_TRACEBACK_CHARS - len(marker)] + marker


def _kill_process_tree(process: subprocess.Popen[str]) -> None:
    """Terminate the timed-out process and any descendants in its process group."""
    if os.name == "nt":
        # Windows CREATE_NEW_PROCESS_GROUP isolates signals, while taskkill /T /F
        # terminates the entire descendant process tree so inherited pipes close.
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        try:
            process.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_command(cmd: list[str], cwd: Path, timeout_s: int) -> CommandResult:
    """Execute a subprocess in ``cwd`` with model credentials removed and a hard timeout.

    Model credentials (any env var containing GEMINI, GOOGLE, API_KEY, TOKEN, SECRET,
    or PASSWORD) are stripped via ``scrubbed_env()`` so generated user/LLM code cannot
    inspect or exfiltrate Student 1-4 API keys.

    Args:
        cmd: Argument vector to launch without a shell.
        cwd: Working directory for the child process (typically ``runs/<id>/project``).
        timeout_s: Per-command wall-clock deadline in seconds.

    Returns:
        :class:`CommandResult` with captured UTF-8 output (capped at 200 KB) and
        ``exit_code=124`` / ``timed_out=True`` if the deadline expired.
    """
    start = monotonic()
    popen_group_kwargs: dict[str, object] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )

    try:
        # Remove all model API keys and secrets from the child process environment.
        child_env = scrubbed_env()
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_group_kwargs,  # type: ignore[arg-type]
        )
    except OSError as exc:
        return CommandResult(
            cmd=list(cmd),
            exit_code=1,
            stdout="",
            stderr=str(exc),
            duration_s=round(monotonic() - start, 4),
            timed_out=False,
        )

    timed_out = False
    stdout = ""
    stderr = ""
    with process:
        try:
            stdout, stderr = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as timeout_exc:
            timed_out = True
            _kill_process_tree(process)
            try:
                rem_out, rem_err = process.communicate(timeout=5)
                stdout = rem_out or ""
                stderr = rem_err or ""
            except subprocess.TimeoutExpired:
                # Preserve partial output from the initial TimeoutExpired if a pipe lingers.
                raw_out = timeout_exc.stdout
                raw_err = timeout_exc.stderr
                stdout = (
                    raw_out.decode("utf-8", errors="replace")
                    if isinstance(raw_out, bytes)
                    else (raw_out or "")
                )
                stderr = (
                    raw_err.decode("utf-8", errors="replace")
                    if isinstance(raw_err, bytes)
                    else (raw_err or "")
                )

    duration = round(monotonic() - start, 4)
    exit_code = 124 if timed_out else (process.returncode if process.returncode is not None else 1)
    return CommandResult(
        cmd=list(cmd),
        exit_code=exit_code,
        stdout=_truncate_output(stdout),
        stderr=_truncate_output(stderr),
        duration_s=duration,
        timed_out=timed_out,
    )


def run_example(project_dir: Path, timeout_s: int) -> CommandResult:
    """Run ``python example.py`` inside the generated project directory.

    Args:
        project_dir: Path to ``runs/<id>/project``.
        timeout_s: Maximum allowed execution time in seconds.

    Returns:
        :class:`CommandResult` for the example execution.
    """
    return run_command([sys.executable, "example.py"], project_dir, timeout_s)


def _resolve_test_id(
    project_dir: Path,
    file_attr: str,
    classname: str,
    name: str,
) -> str:
    """Reconstruct a pytest-style ``file::name`` identifier from JUnit XML attributes."""
    clean_file = file_attr.replace("\\", "/").strip()
    if clean_file:
        if classname:
            parts = classname.split(".")
            # Preserve Test* class nesting when classname ends with a class name.
            if parts and parts[-1][:1].isupper():
                return f"{clean_file}::{parts[-1]}::{name}" if name else f"{clean_file}::{parts[-1]}"
        return f"{clean_file}::{name}" if name else f"{clean_file}::<collection>"

    # Derive file path from dotted classname (e.g. 'tests.test_core' or 'tests.test_core.TestSuite').
    if classname:
        parts = classname.split(".")
        best_file = ""
        class_tail: list[str] = []
        for split_idx in range(len(parts), 0, -1):
            candidate_rel = "/".join(parts[:split_idx]) + ".py"
            if (project_dir / candidate_rel).is_file():
                best_file = candidate_rel
                class_tail = parts[split_idx:]
                break
        if not best_file:
            if parts[-1][:1].isupper() and len(parts) >= 2:
                best_file = "/".join(parts[:-1]) + ".py"
                class_tail = [parts[-1]]
            else:
                best_file = "/".join(parts) + ".py"
        qualifier = "::".join([best_file, *class_tail])
        return f"{qualifier}::{name}" if name else f"{qualifier}::<collection>"

    if name:
        # Collection errors often put 'tests.test_broken' in name with empty classname.
        if "." in name and not name.endswith(".py"):
            candidate_rel = name.replace(".", "/") + ".py"
            if (project_dir / candidate_rel).is_file() or name.startswith("tests."):
                return f"{candidate_rel}::<collection>"
        return name
    return "tests::<collection>"


def _parse_junit_xml(project_dir: Path, junit_path: Path) -> TestSummary | None:
    """Parse pytest's JUnit XML report into a TestSummary, or return None if unavailable."""
    if not junit_path.is_file():
        return None
    try:
        tree = ET.parse(junit_path)
    except (ET.ParseError, OSError):
        return None

    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
    testcases = root.findall(".//testcase")

    passed = 0
    failed = 0
    errors = 0
    skipped = 0
    named_cases = 0
    unnamed_error_cases = 0
    failures: list[dict] = []

    for tc in testcases:
        name = (tc.get("name") or "").strip()
        classname = (tc.get("classname") or "").strip()
        file_attr = (tc.get("file") or "").strip()
        test_id = _resolve_test_id(project_dir, file_attr, classname, name)

        err_el = tc.find("error")
        fail_el = tc.find("failure")
        skip_el = tc.find("skipped")

        if name:
            named_cases += 1
        elif err_el is not None:
            unnamed_error_cases += 1
        else:
            named_cases += 1

        if err_el is not None:
            errors += 1
            failures.append({
                "test_id": test_id,
                "kind": "error",
                "message": (err_el.get("message") or "Test error").strip(),
                "traceback": _trim_traceback(err_el.text or ""),
            })
        elif fail_el is not None:
            failed += 1
            failures.append({
                "test_id": test_id,
                "kind": "failure",
                "message": (fail_el.get("message") or "Assertion failed").strip(),
                "traceback": _trim_traceback(fail_el.text or ""),
            })
        elif skip_el is not None:
            skipped += 1
        else:
            passed += 1

    # Account for any suite-level collection errors not emitted as <testcase> elements.
    suite_error_attr = 0
    for suite in suites:
        try:
            suite_error_attr += int(suite.get("errors") or 0)
        except ValueError:
            pass
    extra_collection_errors = max(0, suite_error_attr - errors)
    errors += extra_collection_errors

    collected = named_cases + unnamed_error_cases + extra_collection_errors
    # Skipped tests count toward collected but NOT toward passed: the spec requires
    # "80% of collected cases passing", so skipping tests cannot inflate pass_rate.
    pass_rate = (passed / collected) if collected > 0 else 0.0

    return TestSummary(
        collected=collected,
        passed=passed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        pass_rate=pass_rate,
        failures=failures,
    )


def _fallback_parse_pytest_output(stdout: str, stderr: str) -> TestSummary:
    """Parse pytest's terminal summary line when JUnit XML was not produced (crash/timeout)."""
    combined = f"{stdout}\n{stderr}"
    counts = {"passed": 0, "failed": 0, "error": 0, "errors": 0, "skipped": 0}
    summary_lines = [
        line for line in reversed(combined.splitlines())
        if any(tok in line for tok in ("passed", "failed", "error", "skipped"))
    ]
    if summary_lines:
        target_line = summary_lines[0]
        for match in re.finditer(r"(\d+)\s+(passed|failed|errors?|skipped)\b", target_line):
            num = int(match.group(1))
            label = match.group(2)
            counts[label] += num

    passed = counts["passed"]
    failed = counts["failed"]
    errors = counts["error"] + counts["errors"]
    skipped = counts["skipped"]
    collected = passed + failed + errors + skipped
    # Skipped counts as NOT passing ("80% of collected cases passing").
    pass_rate = (passed / collected) if collected > 0 else 0.0

    return TestSummary(
        collected=collected,
        passed=passed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        pass_rate=pass_rate,
        failures=[],
    )


def run_tests(
    project_dir: Path,
    junit_path: Path,
    timeout_s: int,
) -> tuple[CommandResult, TestSummary]:
    """Execute pytest on ``project_dir/tests`` and parse JUnit XML into a :class:`TestSummary`.

    Args:
        project_dir: Generated project directory containing ``tests/``.
        junit_path: Destination path for pytest's ``--junitxml`` report.
        timeout_s: Maximum allowed execution time in seconds.

    Returns:
        Tuple of ``(CommandResult, TestSummary)``.
    """
    junit_abs = junit_path.resolve()
    junit_abs.parent.mkdir(parents=True, exist_ok=True)
    junit_abs.unlink(missing_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit_abs}",
    ]
    cmd_res = run_command(cmd, project_dir, timeout_s)
    summary = _parse_junit_xml(project_dir, junit_abs)
    if summary is None:
        summary = _fallback_parse_pytest_output(cmd_res.stdout, cmd_res.stderr)
    return cmd_res, summary


def count_tests(project_dir: Path, timeout_s: int = 60) -> int:
    """Count runnable pytest items via ``pytest --collect-only -q``.

    Args:
        project_dir: Generated project directory containing ``tests/``.
        timeout_s: Maximum allowed collection time in seconds.

    Returns:
        Number of collected test node ID lines containing ``::``.
    """
    if not (project_dir / "tests").is_dir():
        return 0
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
    ]
    res = run_command(cmd, project_dir, timeout_s)
    count = 0
    for line in res.stdout.splitlines():
        stripped = line.strip()
        if "::" in stripped and not stripped.startswith(("=", "ERROR", "FAILED", "_")):
            count += 1
    return count


def integration_check(project_dir: Path, package: str, settings: Settings) -> dict:
    """Verify baseline project integrity before launching the testing loop.

    Checks:
        1. Core required files exist (``<package>/__init__.py``, ``<package>/__main__.py``,
           ``example.py``, ``README.md``, ``requirements.txt``).
        2. ``python -m compileall -q .`` succeeds.
        3. ``python -c "import <package>"`` succeeds.
        4. ``python example.py`` runs and exits 0.

    Args:
        project_dir: Generated project directory (``runs/<id>/project``).
        package: Generated Python package identifier.
        settings: Run configuration supplying ``example_timeout_s``.

    Returns:
        JSON-serializable dictionary ``{"ok", "missing_files", "compile", "import", "example"}``
        with each :class:`CommandResult` converted to a dict.
    """
    core_required = [
        f"{package}/__init__.py",
        f"{package}/__main__.py",
        "example.py",
        "README.md",
        "requirements.txt",
    ]
    missing_files = [rel for rel in core_required if not (project_dir / rel).is_file()]

    compile_res = run_command(
        [sys.executable, "-m", "compileall", "-q", "."],
        project_dir,
        settings.example_timeout_s,
    )
    if package.isidentifier():
        import_res = run_command(
            [sys.executable, "-c", f"import {package}"],
            project_dir,
            settings.example_timeout_s,
        )
    else:
        import_res = CommandResult(
            cmd=[sys.executable, "-c", "import <invalid>"],
            exit_code=1,
            stdout="",
            stderr=f"Invalid Python package identifier: {package!r}",
            duration_s=0.0,
            timed_out=False,
        )
    example_res = run_example(project_dir, settings.example_timeout_s)

    ok = (
        not missing_files
        and compile_res.exit_code == 0
        and import_res.exit_code == 0
        and example_res.exit_code == 0
    )
    return {
        "ok": ok,
        "missing_files": missing_files,
        "compile": asdict(compile_res),
        "import": asdict(import_res),
        "example": asdict(example_res),
    }


def _render_execution_text(
    exec_res: ExecutionResult,
    *,
    meets_threshold: bool,
    pass_threshold: float,
) -> str:
    """Format a human-readable execution summary for execution_output.txt and CLI display."""
    ex = exec_res.example
    ts = exec_res.tests
    sm = exec_res.summary
    lines = [
        "=== SWE 119 AI Coder — Project Execution Output ===",
        "",
        f"[1] Example: {' '.join(ex.cmd)}",
        f"    Exit code : {ex.exit_code}{' (TIMED OUT)' if ex.timed_out else ''}",
        f"    Duration  : {ex.duration_s:.2f}s",
    ]
    if ex.stdout.strip():
        lines.extend(["    --- stdout ---", ex.stdout.rstrip()])
    if ex.stderr.strip():
        lines.extend(["    --- stderr ---", ex.stderr.rstrip()])

    lines.extend([
        "",
        f"[2] Pytest Suite: {' '.join(ts.cmd)}",
        f"    Exit code : {ts.exit_code}{' (TIMED OUT)' if ts.timed_out else ''}",
        f"    Duration  : {ts.duration_s:.2f}s",
        f"    Collected : {sm.collected} | Passed: {sm.passed} | Failed: {sm.failed} "
        f"| Errors: {sm.errors} | Skipped: {sm.skipped}",
        f"    Pass rate : {sm.pass_rate * 100:.1f}% "
        f"(threshold {pass_threshold * 100:.0f}% met: {'YES' if meets_threshold else 'NO'})",
    ])

    if sm.failures:
        lines.extend(["", "=== Failure Details ==="])
        for item in sm.failures:
            lines.append(f"- [{item['kind'].upper()}] {item['test_id']}: {item['message']}")
            if item.get("traceback"):
                lines.append(item["traceback"])

    lines.extend(["", f"Overall exit code: {exec_res.exit_code}", ""])
    return "\n".join(lines)


def run_project(run_dir: Path, settings: Settings, save: bool = True) -> ExecutionResult:
    """Run ``example.py`` followed by ``pytest tests`` for a run directory.

    Per AI_Coder_Spec.md, ``ExecutionResult.exit_code`` is nonzero if and only if either
    the example command or the pytest command exits with a nonzero status. Whether the
    suite meets the 80% / minimum-test release threshold is recorded separately under
    ``meets_threshold`` in ``execution_output.json``.

    Args:
        run_dir: Run directory (``runs/<run-id>``) containing ``project/``.
        settings: Run configuration supplying timeouts and thresholds.
        save: When True, writes ``execution_output.json``, ``execution_output.txt``, and
            ``reports/junit_final.xml`` inside ``run_dir``.

    Returns:
        :class:`ExecutionResult` with both command results, parsed test summary, and exit code.
    """
    project_dir = safe_join(run_dir, "project")
    example_res = run_example(project_dir, settings.example_timeout_s)

    if save:
        junit_path = safe_join(run_dir, "reports/junit_final.xml")
        tests_res, summary = run_tests(project_dir, junit_path, settings.pytest_timeout_s)
    else:
        with tempfile.TemporaryDirectory(prefix="ai-coder-junit-") as tmp_dir:
            junit_path = Path(tmp_dir) / "junit_final.xml"
            tests_res, summary = run_tests(project_dir, junit_path, settings.pytest_timeout_s)

    # Nonzero if and only if either command failed (124 if timed out).
    if example_res.exit_code == 0 and tests_res.exit_code == 0:
        overall_exit = 0
    elif example_res.timed_out or tests_res.timed_out:
        overall_exit = 124
    else:
        overall_exit = 1

    result = ExecutionResult(
        example=example_res,
        tests=tests_res,
        summary=summary,
        exit_code=overall_exit,
    )

    meets_threshold = (
        summary.collected >= settings.min_tests
        and summary.pass_rate >= settings.pass_threshold
    )

    if save:
        payload = {
            "example": asdict(example_res),
            "tests": asdict(tests_res),
            "summary": asdict(summary),
            "exit_code": overall_exit,
            "meets_threshold": meets_threshold,
            "pass_threshold": settings.pass_threshold,
            "min_tests": settings.min_tests,
        }
        atomic_write_text(
            safe_join(run_dir, "execution_output.json"),
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )
        atomic_write_text(
            safe_join(run_dir, "execution_output.txt"),
            _render_execution_text(
                result,
                meets_threshold=meets_threshold,
                pass_threshold=settings.pass_threshold,
            ),
        )

    return result
