# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/runner.py — Run and report on a saved generated project.
"""Execute project commands and expose the same results to the coordinator, CLI, and GUI."""

from __future__ import annotations

import json
import keyword
import os
import re
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic

from ai_coder.code_inspect import audit_tests
from ai_coder.config import Settings, scrubbed_env
from ai_coder.plan_schema import PROJECT_TEST_SCRIPT, file_owner, required_files
from ai_coder.run_store import RunStore, safe_join


@dataclass
class CommandResult:
    """Store the command result."""

    cmd: list[str]
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool


@dataclass
class TestSummary:
    """Store pytest counts and the per-case evidence used during triage."""

    collected: int
    passed: int
    failed: int
    errors: int
    skipped: int
    pass_rate: float
    failures: list[dict]
    has_junit_report: bool = True


@dataclass
class ExecutionResult:
    """Report the example, application tests and optional project release check."""

    example: CommandResult
    tests: CommandResult
    summary: TestSummary
    exit_code: int
    meets_threshold: bool = False
    release_check: CommandResult | None = None


def _limit_output(output: str, limit: int = 200_000) -> str:
    """Keep the heading and tail of long UTF-8 output, including its diagnostic summary."""
    data = output.encode("utf-8")
    marker = b"\n[output truncated]\n"
    if len(data) <= limit:
        return output
    head = (limit - len(marker)) // 2
    tail = limit - len(marker) - head
    return (data[:head] + marker + data[-tail:]).decode("utf-8", errors="ignore")


def _kill_posix_group(pid: int) -> None:
    """A process group may already have exited when the timeout fires."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


# Use the base interpreter because a Windows venv executable can itself be a launcher.
# The isolated supervisor waits for job assignment before it creates any descendants.
_WINDOWS_SUPERVISOR = """
import subprocess
import sys

if sys.stdin.buffer.read(1) == b'1':
    sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))
"""


@contextmanager
def _command_tree(process: subprocess.Popen[str]) -> Iterator[Callable[[], None]]:
    """Provide a termination operation for the whole command tree."""
    if os.name != "nt":
        yield lambda: _kill_posix_group(process.pid)
        return

    import ctypes
    from ctypes.wintypes import HANDLE

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = HANDLE
    job = kernel.CreateJobObjectW(None, None)
    try:
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        # Popen owns this process handle until it is reaped. Explicit HANDLEs
        # preserve the full pointer width when calling through ctypes.
        if not kernel.AssignProcessToJobObject(HANDLE(job), HANDLE(int(process._handle))):
            raise ctypes.WinError(ctypes.get_last_error())

        terminated = False

        def terminate() -> None:
            """Stop the supervisor and every command in this job once."""
            nonlocal terminated
            if not terminated:
                if not kernel.TerminateJobObject(HANDLE(job), 124):
                    raise ctypes.WinError(ctypes.get_last_error())
                terminated = True

        try:
            yield terminate
        finally:
            terminate()
    except BaseException:
        # Assignment can fail before the supervisor receives its start byte.
        process.kill()
        raise
    finally:
        if job:
            kernel.CloseHandle(HANDLE(job))


def run_command(cmd: list[str], cwd: Path, timeout_s: int) -> CommandResult:
    """Run a command and save its output."""
    start = monotonic()
    windows = os.name == "nt"
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if windows else {"start_new_session": True}
    argv = [sys._base_executable, "-I", "-S", "-c", _WINDOWS_SUPERVISOR, *cmd] if windows else cmd
    timed_out = False

    try:
        # Capture stdout/stderr via temporary files instead of PIPE so an escaped
        # grandchild process cannot hold reader threads open past timeout on Windows.
        with (
            tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as out_file,
            tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err_file,
            subprocess.Popen(
                argv,
                cwd=cwd,
                # Generated programs must never inherit model keys or credentials.
                env=scrubbed_env({"PYTHONIOENCODING": "utf-8"}),
                stdin=subprocess.PIPE if windows else subprocess.DEVNULL,
                stdout=out_file,
                stderr=err_file,
                text=True,
                encoding="utf-8",
                errors="replace",
                **group,
            ) as process,
        ):
            with _command_tree(process) as terminate:
                if windows and process.stdin is not None:
                    try:
                        process.stdin.write("1")
                        process.stdin.close()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
            out_file.seek(0)
            stdout = out_file.read()
            err_file.seek(0)
            stderr = err_file.read()
    except OSError as error:
        return CommandResult(cmd, 1, "", str(error), monotonic() - start, False)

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


def _case_id(case: ET.Element, modules: dict[str, str]) -> str:
    """Recover a project-relative pytest node ID from xunit1 or xunit2 attributes."""
    name = case.get("name") or "<collection>"
    classname = case.get("classname", "")
    # Depending on pytest's rootdir, classname can include ancestor directories.
    # Collection errors in xunit2 use the dotted module itself as the case name.
    dotted = "." + (classname or name) + "."
    for module in sorted(modules, key=len, reverse=True):
        path = modules[module]
        _, match, after = dotted.rpartition("." + module + ".")
        if match:
            if not classname:
                return path + "::<collection>"
            classes = [part for part in after.split(".") if part]
            return "::".join([path, *classes, name])
    path = case.get("file") or classname.replace(".", "/") + ".py"
    if not classname and not case.get("file"):
        path = "<collection>"
    return path.replace("\\", "/") + "::" + name


def _summary(passed: int, failed: int, errors: int, skipped: int, failures: list[dict]) -> TestSummary:
    """Compute the fraction of all collected cases that actually passed."""
    # The goal is “80% of collected cases passing”, so skipped cases remain in the denominator.
    collected = passed + failed + errors + skipped
    return TestSummary(collected, passed, failed, errors, skipped,
                       passed / collected if collected else 0.0, failures)


def _read_junit(path: Path, project_dir: Path) -> TestSummary:
    """Count each pytest node once, keeping its most severe outcome."""
    root = ET.parse(path).getroot()
    modules = {
        ".".join(source.relative_to(project_dir).with_suffix("").parts): source.relative_to(project_dir).as_posix()
        for source in (project_dir / "tests").rglob("*.py")
    }
    passed: set[str] = set()
    skipped: set[str] = set()
    failures: dict[str, dict] = {}
    for case in root.iter("testcase"):
        test_id = _case_id(case, modules)
        detail = case.find("error")
        if detail is None:
            detail = case.find("failure")
        if detail is not None:
            message = detail.get("message", "")
            traceback = "".join(detail.itertext())
            # A failure followed by a teardown error produces two JUnit cases
            # with the same node ID. Preserve both diagnostics in one verdict.
            evidence = failures.get(test_id)
            if evidence is None:
                failures[test_id] = {
                    "test_id": test_id, "kind": detail.tag, "message": message,
                    "traceback": _limit_output(traceback, 4096),
                }
            else:
                if detail.tag == "error":
                    evidence["kind"] = "error"
                evidence["message"] += "\n" + message
                evidence["traceback"] = _limit_output(evidence["traceback"] + "\n\n" + traceback, 4096)
        elif case.find("skipped") is not None:
            skipped.add(test_id)
        else:
            passed.add(test_id)
    errors = sum(item["kind"] == "error" for item in failures.values())
    return _summary(
        len(passed - skipped - failures.keys()),
        len(failures) - errors,
        errors,
        len(skipped - failures.keys()),
        list(failures.values()),
    )


def _summary_from_output(command: CommandResult) -> TestSummary:
    """Use the last pytest totals line if a crash or timeout prevented a complete XML report."""
    totals = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)\b")
    output = command.stdout + "\n" + command.stderr
    for line in reversed(output.splitlines()):
        if not re.match(r"^\d+ \w+", line.strip("= ")) or not re.search(r"\bin \d+(?:\.\d+)?s\b", line):
            continue
        counts = {kind: int(value) for value, kind in totals.findall(line)}
        if counts:
            return _summary(counts.get("passed", 0), counts.get("failed", 0),
                            counts.get("error", 0) + counts.get("errors", 0),
                            sum(counts.get(kind, 0) for kind in ("skipped", "xfailed", "xpassed")), [])
    return _summary(0, 0, 0, 0, [])


def run_tests(project_dir: Path, junit_path: Path, timeout_s: int) -> tuple[CommandResult, TestSummary]:
    """Execute the project's suite and return the command and its machine-readable results."""
    junit_path = junit_path.absolute()
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    # A timeout on replay must not silently inherit a previous run's test results.
    junit_path.unlink(missing_ok=True)
    command = run_command(
        [sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider", f"--junitxml={junit_path}"],
        project_dir, timeout_s,
    )
    try:
        summary = _read_junit(junit_path, project_dir)
    except (FileNotFoundError, ET.ParseError):
        summary = _summary_from_output(command)
        summary.has_junit_report = False
    return command, summary


def count_tests(project_dir: Path, timeout_s: int = 60) -> int:
    """Count collected node IDs, including each parameterized case."""
    command = run_command(
        [sys.executable, "-m", "pytest", "tests", "--collect-only", "-q", "-p", "no:cacheprovider"],
        project_dir, timeout_s,
    )
    return sum("::" in line for line in command.stdout.splitlines())


def integration_check(project_dir: Path, package: str, settings: Settings) -> dict:
    """Check planned artifacts, compilation, package import, and the complete example workflow."""
    if not package.isidentifier() or keyword.iskeyword(package):
        raise ValueError(f"Invalid package name: {package!r}")
    project_dir = project_dir.resolve()
    plan_path = safe_join(project_dir.parent, "build_plan.json")
    plan = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.is_file() else {}
    expected = dict.fromkeys(required_files({**plan, "package": package}))
    for task in plan.get("tasks", []):
        expected.update(dict.fromkeys(task["files"]))
    missing = [rel for rel in expected if not safe_join(project_dir, rel).is_file()]
    timeout = settings.example_timeout_s
    # Repair attempts can replace same-size source within one filesystem timestamp tick.
    # Hash-checked bytecode ensures that imports after a repair execute the current source.
    compiled = run_command(
        [sys.executable, "-m", "compileall", "-q", "-f", "--invalidation-mode", "checked-hash", "."],
        project_dir, timeout,
    )
    imported = run_command([sys.executable, "-c", f"import {package}"], project_dir, timeout)
    example = run_example(project_dir, timeout)
    return {
        "ok": not missing and all(cmd.exit_code == 0 for cmd in (compiled, imported, example)),
        "missing_files": missing, "compile": asdict(compiled), "import": asdict(imported),
        "example": asdict(example),
    }


def valid_suite(command: CommandResult, summary: TestSummary, min_tests: int,
                audit_problems: list[dict]) -> bool:
    """A grade requires a complete run of enough tests with a clean audit."""
    return (summary.has_junit_report and summary.collected >= min_tests and not audit_problems
            and not command.timed_out and command.exit_code in (0, 1))


def format_execution(result: ExecutionResult, threshold: float) -> str:
    """Render the same command output, counts and failure details for CLI and text reports."""
    lines = []
    commands = [("Example", result.example), ("Tests", result.tests)]
    if result.release_check is not None:
        commands.append(("Release check", result.release_check))
    for label, command in commands:
        timeout = ", timed out" if command.timed_out else ""
        lines.append(f"{label} (exit {command.exit_code}{timeout})")
        for output in (command.stdout, command.stderr):
            if output:
                lines.append(output.rstrip())
    summary = result.summary
    lines.extend([
        f"Collected: {summary.collected}, passed: {summary.passed}, failed: {summary.failed}, "
        f"errors: {summary.errors}, skipped: {summary.skipped}",
        f"Pass rate: {summary.pass_rate:.1%} (threshold {threshold:.0%}, "
        f"threshold met: {'yes' if result.meets_threshold else 'no'})",
    ])
    for failure in summary.failures:
        lines.extend([f"{failure['kind']} {failure['test_id']}: {failure['message']}", failure["traceback"]])
    return "\n".join(lines) + "\n"


def run_project(run_dir: Path, settings: Settings, save: bool = True) -> ExecutionResult:
    """Run the example, pytest and any project release check, optionally saving reports."""
    run_dir = run_dir.resolve()
    store = RunStore.open(run_dir.parent, run_dir.name)
    plan = store.read_json("build_plan.json", {})
    dependencies = plan.get("dependencies", []) if isinstance(plan, dict) else []
    example = run_example(store.project_dir, settings.example_timeout_s)
    if save:
        junit_path = safe_join(store.reports_dir, "junit_final.xml")
        tests, summary = run_tests(store.project_dir, junit_path, settings.pytest_timeout_s)
    else:
        with tempfile.TemporaryDirectory() as temp_dir:
            tests, summary = run_tests(store.project_dir, Path(temp_dir) / "junit_final.xml", settings.pytest_timeout_s)
    # The threshold is a grading metric. The CLI exit status reports actual subprocess failures.
    problems = audit_tests(store.project_dir, dependencies=dependencies if isinstance(dependencies, list) else [])
    suite_ok = valid_suite(tests, summary, settings.min_tests, problems)
    meets_threshold = example.exit_code == 0 and suite_ok and summary.pass_rate >= settings.pass_threshold
    exit_code = example.exit_code or tests.exit_code
    release_check = None
    if safe_join(store.project_dir, PROJECT_TEST_SCRIPT).is_file() or (
        isinstance(plan, dict) and file_owner(plan, PROJECT_TEST_SCRIPT)
    ):
        release_check = run_command([sys.executable, PROJECT_TEST_SCRIPT], store.project_dir, settings.pytest_timeout_s)
        meets_threshold = meets_threshold and tests.exit_code == 0 and summary.passed == summary.collected
        meets_threshold = meets_threshold and release_check.exit_code == 0
        exit_code = exit_code or release_check.exit_code or int(not meets_threshold)
    result = ExecutionResult(example, tests, summary, exit_code, meets_threshold, release_check)
    if save:
        store.write_json("execution_output.json", asdict(result))
        store.write_text("execution_output.txt", format_execution(result, settings.pass_threshold))
    return result
