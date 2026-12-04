# Author: Nanfang Yang | Student ID: 14544976
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/coordinator.py — Coordinate generation, testing and replay.
"""Public async and synchronous entry points for generating one project."""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .agents.orchestrator_agent import OrchestratorAgent
from .agents.testing_agent import TestingAgent
from .config import Settings
from .events import ProgressCallback, ProgressEvent, StageError, emit
from .llm_client import InstrumentedLLMClient, Transport
from .mcp_client import ArtifactClient
from .plan_schema import PROJECT_TEST_SCRIPT, file_owner
from .run_store import RunStore, safe_join
from .runner import ExecutionResult, integration_check, run_project
from .test_loop import TestFixLoop
from .usage import UsageTracker
from .worker_pool import CodingWorkerPool

_EVENT_LOOP_ERROR = re.compile(
    r"(?m)^RuntimeError: (?:Cannot run the event loop while another loop is running"
    r"|asyncio\.run\(\) cannot be called from a running event loop)"
)


@dataclass
class RunResult:
    """Persisted run identity, terminal outcome and provider accounting."""

    run_id: str
    state: str
    failed_stage: str | None
    message: str
    best_attempt: int | None
    pass_rate: float | None
    usage: dict
    partial_usage: bool


def _package_launch_owners(plan: dict, output: str, project_dir: Path) -> list[str]:
    """Find the executable entry point or the source that launches an unexecutable package."""
    missing = re.search(r"No module named ['\"]?([\w.]+)\.__main__['\"]?;", output)
    if missing is None:
        return []
    module = missing.group(1)
    entry_point = module.replace(".", "/") + "/__main__.py"
    if file_owner(plan, entry_point):
        return [entry_point]

    launch = re.compile(rf"['\"]-m['\"]\s*,\s*['\"]{re.escape(module)}['\"]")
    paths = []
    for task in plan["tasks"]:
        for path in task["files"]:
            if not path.endswith(".py"):
                continue
            try:
                source = safe_join(project_dir, path).read_text(encoding="utf-8")
            except (OSError, ValueError):
                continue
            if launch.search(source):
                paths.append(path)
    return paths


def _traceback_owner(plan: dict, output: str, project_dir: Path) -> str | None:
    """Find the owned file that caused the failure."""
    tracebacks = re.split(r"(?m)^\s*Traceback \(most recent call last\):", output)
    failed_sdk_import = next((part for part in tracebacks if re.search(
        r"ModuleNotFoundError: No module named ['\"]mcp\.server\.(?:fastmcp|mcpserver)['\"]", part
    )), "")
    failed_event_loop = next((part for part in tracebacks if _EVENT_LOOP_ERROR.search(part)), "")
    for candidate in (failed_sdk_import, failed_event_loop, output):
        frames = re.findall(r"""(?:File |compiling )['"]([^'"]+)['"]""", candidate)
        frames.extend(re.findall(r"(?m)^\s*([^\r\n]+?\.py):\d+\b", candidate))
        for frame in reversed(frames):
            try:
                path = (project_dir / frame).resolve().relative_to(project_dir).as_posix()
            except (ValueError, OSError):
                continue
            if file_owner(plan, path):
                return path
    return None


def _generated_test_owners(plan: dict, output: str, project_dir: Path) -> list[str]:
    names = set(re.findall(r"(?m)^(?:FAILED|ERROR) [^\n]*?::(test_\w+)", output))
    if not names:
        return []
    definitions = re.compile(r"(?m)^\s*(?:async )?def (" + "|".join(sorted(names)) + r")\s*\(")
    owners = []
    for task in plan["tasks"]:
        for path in task["files"]:
            if path.endswith(".py"):
                try:
                    source = safe_join(project_dir, path).read_text(encoding="utf-8")
                except (OSError, ValueError):
                    continue
                if definitions.search(source):
                    owners.append(path)
    return owners


def _integration_fixes(plan: dict, report: dict, project_dir: Path) -> list[dict]:
    """Route each failed command to the deepest owned project frame in its traceback."""
    project_dir = project_dir.resolve()
    evidence: dict[str, list[str]] = {}
    for path in report["missing_files"]:
        evidence.setdefault(path, []).append(f"Missing required file: {path}")
    for command in ("compile", "import", "example", "release"):
        if command not in report:
            continue
        result = report[command]
        if result["exit_code"] == 0:
            continue
        output = f"{command} failed:\n{result['stdout']}\n{result['stderr']}"
        owner_paths = _package_launch_owners(plan, output, project_dir)
        if command == "release":
            owner_paths.extend(_generated_test_owners(plan, output, project_dir))
            traceback_owner = _traceback_owner(plan, output, project_dir)
            if traceback_owner:
                owner_paths.append(traceback_owner)
        if not owner_paths:
            if "Traceback (most recent call last):" in output and not (
                _EVENT_LOOP_ERROR.search(output) or "No module named 'mcp.server." in output
            ):
                previous = ""
                for traceback in output.split("Traceback (most recent call last):"):
                    if not previous.rstrip().endswith((
                        "The above exception was the direct cause of the following exception:",
                        "During handling of the above exception, another exception occurred:",
                    )):
                        owner = _traceback_owner(plan, traceback, project_dir)
                        if owner and owner not in owner_paths:
                            owner_paths.append(owner)
                    previous = traceback
            if not owner_paths:
                fallback = PROJECT_TEST_SCRIPT if command == "release" else "example.py"
                owner_paths = [_traceback_owner(plan, output, project_dir) or fallback]
        if command == "example" and _EVENT_LOOP_ERROR.search(result["stderr"]):
            evidence.setdefault("example.py", []).append(
                "Keep the MCP session in its async task and call the sync workflow with "
                "await asyncio.to_thread(...). Do not block the session event loop.\n" + output
            )
        for owner_path in owner_paths:
            evidence.setdefault(owner_path, []).append(output)
    items = []
    for task in plan["tasks"]:
        diagnostics = [message for path in task["files"] for message in evidence.get(path, [])]
        if diagnostics:
            items.append({"id": f"integration-{task['id']}", "kind": "integration",
                          "files": task["files"], "reports": [], "error_output": "\n".join(dict.fromkeys(diagnostics)),
                          "context_files": list(dict.fromkeys(
                              [entry["module"] for entry in plan["public_interface"]]
                              + [path for owner in plan["tasks"] for path in owner["files"]
                                 if "fixtures" in path.split("/")]
                          ))})
    return items


async def _final_execution(plan: dict, store: RunStore, pool: CodingWorkerPool,
                           settings: Settings) -> ExecutionResult:
    execution = await asyncio.to_thread(run_project, store.run_dir, settings)
    for attempt in range(settings.max_integration_fixes):
        release = execution.release_check
        if release is None or release.exit_code == 0 or execution.tests.exit_code or execution.example.exit_code:
            break
        items = _integration_fixes(plan, {"missing_files": [], "release": asdict(release)},
                                   store.project_dir)
        if not items:
            break
        snapshot = f"before_release_fix_{attempt + 1}"
        store.snapshot_project(snapshot)
        try:
            fixes = await pool.run_fixes(plan, items, stage="finalize")
            if not any(fix["changed_files"] for fix in fixes):
                break
            replay = asyncio.create_task(asyncio.to_thread(run_project, store.run_dir, settings))
            try:
                revised = await asyncio.shield(replay)
            except asyncio.CancelledError:
                await asyncio.gather(replay, return_exceptions=True)
                raise
        except BaseException:
            store.restore_snapshot(snapshot)
            raise
        if revised.example.exit_code or revised.tests.exit_code or revised.summary.passed < execution.summary.passed:
            store.write_json(f"reports/rejected_release_fix_{attempt + 1}.json", asdict(revised))
            store.restore_snapshot(snapshot)
            execution = await asyncio.to_thread(run_project, store.run_dir, settings)
            break
        execution = revised
    return execution


class Coordinator:
    """Create a separate store, usage ledger and key pool for each generation."""

    def __init__(self, settings: Settings, progress: ProgressCallback | None = None,
                 transport: Transport | None = None) -> None:
        """Accept an optional transport for offline runs."""
        self.settings = settings
        self.progress = progress
        self.transport = transport

    async def generate(self, brief: str, input_manifest: list[dict]) -> RunResult:
        """Generate the project and retain diagnostics and the best tested version."""
        store = RunStore.create(self.settings.runs_dir, brief, input_manifest)
        tracker = UsageTracker(store.run_dir)
        llm = InstrumentedLLMClient(self.settings, tracker, logger=store.logger, transport=self.transport)
        pool = CodingWorkerPool(settings=self.settings, llm=llm, store=store, progress=self.progress)
        stage = "created"
        best_attempt: int | None = None
        pass_rate: float | None = None
        failed_stage: str | None = None

        def transition(next_stage: str, state: str = "running", message: str = "", **fields: Any) -> None:
            """Publish the same stage boundary to storage, log and callback."""
            nonlocal stage
            stage = next_stage
            store.set_status(state=state, stage=stage, message=message, **fields)
            store.logger.log("stage_transition", stage=stage, state=state, message=message, **fields)
            emit(self.progress, ProgressEvent(stage, "coordinator", state, message, data=fields))

        def artifacts(role: str) -> ArtifactClient:
            """Bind one MCP server to the agent's role and run."""
            return ArtifactClient(store.run_dir, role, f"{role}_agent", store.logger, self.settings.mcp_timeout_s)

        try:
            transition("orchestrator")
            async with artifacts("orchestrator") as client:
                planner = OrchestratorAgent("orchestrator_agent", llm, client, self.settings, store.logger, store.run_id)
                plan = await planner.plan()
            transition("coding")
            await pool.run_tasks(plan)
            transition("integration")
            for attempt in range(self.settings.max_integration_fixes + 1):
                report = await asyncio.to_thread(integration_check, store.project_dir, plan["package"], self.settings)
                store.write_json("reports/integration_check.json", report)
                if report["ok"]:
                    break
                items = _integration_fixes(plan, report, store.project_dir)
                if attempt == self.settings.max_integration_fixes or not items:
                    raise StageError(stage, "Integration checks failed. See reports/integration_check.json.")
                fixes = await pool.run_fixes(plan, items, stage=stage)
                if not any(fix["changed_files"] for fix in fixes):
                    raise StageError(stage, "Integration repair made no changes. See reports/integration_check.json.")

            transition("testing")
            async with artifacts("testing") as client:
                tester = TestingAgent("testing_agent", llm, client, self.settings, store.logger, store.run_id)
                loop = TestFixLoop(settings=self.settings, store=store, testing_agent=tester,
                                   pool=pool, progress=self.progress)
                transition("test_loop")
                outcome = await loop.run(plan)
            best_attempt, pass_rate = outcome.best_attempt, outcome.best.pass_rate
            transition("finalize")
            execution = await _final_execution(plan, store, pool, self.settings)
            if execution.example.exit_code:
                raise StageError(stage, "The final example failed. See execution_output.txt.")
            pass_rate = execution.summary.pass_rate
            if execution.release_check is not None and execution.release_check.exit_code:
                raise StageError(stage, "The project release check failed. See execution_output.txt.")
            passed = outcome.met_threshold and execution.meets_threshold
            state = "succeeded" if passed else "below_threshold"
            message = f"Returned attempt {best_attempt} with {execution.summary.passed}/{execution.summary.collected} tests passing."
        except Exception as exc:
            failed_stage = exc.stage if isinstance(exc, StageError) else stage
            stage = failed_stage
            state = "failed"
            message = str(exc) or type(exc).__name__
            # A retry may have stopped after restoring an earlier snapshot.
            summary = store.read_json("reports/test_loop_summary.json", {})
            if not isinstance(summary, dict):
                summary = {}
            best_attempt = summary.get("best_attempt", best_attempt)
            for record in summary.get("history", []):
                if record["attempt"] == best_attempt:
                    pass_rate = record["pass_rate"]
        except asyncio.CancelledError:
            transition(stage, "failed", "Generation cancelled.", failed_stage=stage)
            raise
        finally:
            try:
                if self.transport is None:
                    await llm.transport.aclose()
            finally:
                tracker.flush()
        transition(stage, state, message, failed_stage=failed_stage, best_attempt=best_attempt,
                   pass_rate=pass_rate, partial_usage=tracker.is_partial())
        return RunResult(store.run_id, state, failed_stage, message, best_attempt, pass_rate,
                         tracker.usage_report(), tracker.is_partial())

    def generate_sync(self, brief: str, input_manifest: list[dict]) -> RunResult:
        """Run the pipeline from a synchronous application."""
        return asyncio.run(self.generate(brief, input_manifest))
