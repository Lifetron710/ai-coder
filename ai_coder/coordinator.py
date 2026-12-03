# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/coordinator.py — End-to-end multi-agent pipeline coordinator over MCP.
"""Coordinate orchestrator, parallel coding pool, integration checks, test-fix loop, and final run."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_coder.agents.orchestrator_agent import OrchestratorAgent
from ai_coder.agents.testing_agent import TestingAgent
from ai_coder.config import Settings
from ai_coder.events import ProgressCallback, ProgressEvent, StageError, emit
from ai_coder.llm_client import GeminiTransport, InstrumentedLLMClient, LLMError, Transport
from ai_coder.mcp_client import ArtifactClient, HandoffError
from ai_coder.plan_schema import file_owner, required_files
from ai_coder.run_store import RunStore
from ai_coder.runner import integration_check, run_project
from ai_coder.test_loop import TestFixLoop
from ai_coder.usage import UsageTracker
from ai_coder.worker_pool import CodingWorkerPool

_TRACEBACK_FRAME_RE = re.compile(r'File "([^"]+)", line (\d+)')


@dataclass
class RunResult:
    """Summary returned by Coordinator after finishing or stopping a generation run."""

    run_id: str
    state: str
    failed_stage: str | None
    message: str
    best_attempt: int | None
    pass_rate: float | None
    usage: dict
    partial_usage: bool


def _project_rel_from_frame(raw_frame_path: str, project_dir: Path) -> str | None:
    """Resolve a traceback frame path to a project-relative POSIX path if inside project_dir."""
    normalized = raw_frame_path.replace("\\", "/").strip()
    if normalized.startswith("./"):
        normalized = normalized[2:]

    proj_resolved = project_dir.resolve()
    try:
        candidate = Path(raw_frame_path)
        if not candidate.is_absolute():
            candidate = (proj_resolved / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if candidate.is_relative_to(proj_resolved):
            rel = candidate.relative_to(proj_resolved).as_posix()
            if not rel.casefold().startswith("tests/"):
                return rel
    except (OSError, ValueError):
        pass

    # Fallback lexical check for relative paths emitted inside cwd=project_dir.
    if not normalized.startswith("/") and ":" not in normalized and ".." not in normalized.split("/"):
        if (project_dir / normalized).is_file() and not normalized.casefold().startswith("tests/"):
            return normalized
    return None


def _build_integration_work_items(
    plan: dict,
    check: dict[str, Any],
    project_dir: Path,
    round_num: int,
) -> list[dict]:
    """Route missing files and compile/import/example failures to their owning tasks."""
    tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and "id" in t]
    if not tasks:
        return []
    tasks_by_id: dict[str, dict] = {str(t["id"]): t for t in tasks}

    example_owner = file_owner(plan, "example.py")
    if example_owner is None or example_owner not in tasks_by_id:
        example_owner = str(tasks[-1]["id"])

    interface_modules = [
        str(item["module"])
        for item in (plan.get("public_interface") or [])
        if isinstance(item, dict) and isinstance(item.get("module"), str)
    ]

    owner_reasons: dict[str, list[dict]] = {}
    owner_errors: dict[str, list[str]] = {}

    # 1. Missing required files go directly to their declared owner task.
    for missing_rel in check.get("missing_files") or []:
        owner_tid = file_owner(plan, missing_rel)
        if owner_tid is None or owner_tid not in tasks_by_id:
            owner_tid = example_owner
        owner_reasons.setdefault(owner_tid, []).append({
            "issue": "missing_file",
            "path": missing_rel,
            "detail": f"Required file {missing_rel!r} is missing from project/.",
        })
        owner_errors.setdefault(owner_tid, []).append(f"Missing required file: {missing_rel}")

    # 2. Failing compile / import / example steps route via the last traceback frame in project/.
    for step_name in ("compile", "import", "example"):
        step_res = check.get(step_name)
        if not isinstance(step_res, dict) or step_res.get("exit_code", 0) == 0:
            continue
        combined_out = (
            f"[{step_name}] exit_code={step_res.get('exit_code')}\n"
            f"{step_res.get('stdout', '')}\n{step_res.get('stderr', '')}"
        ).strip()

        last_proj_rel: str | None = None
        for match in _TRACEBACK_FRAME_RE.finditer(combined_out):
            rel = _project_rel_from_frame(match.group(1), project_dir)
            if rel is not None:
                last_proj_rel = rel

        owner_tid = file_owner(plan, last_proj_rel) if last_proj_rel else None
        if owner_tid is None or owner_tid not in tasks_by_id:
            owner_tid = example_owner

        owner_reasons.setdefault(owner_tid, []).append({
            "issue": f"{step_name}_failed",
            "frame_file": last_proj_rel or "example.py",
            "detail": f"Integration step '{step_name}' exited with {step_res.get('exit_code')}.",
        })
        owner_errors.setdefault(owner_tid, []).append(combined_out)

    work_items: list[dict] = []
    for owner_tid, reasons in owner_reasons.items():
        task = tasks_by_id[owner_tid]
        owned_files = list(dict.fromkeys(task.get("files") or []))
        owned_set = set(owned_files)
        context_files = [m for m in dict.fromkeys(interface_modules) if m not in owned_set]
        work_items.append({
            "id": f"integration_r{round_num}_{owner_tid}",
            "kind": "integration",
            "files": owned_files,
            "reports": reasons,
            "error_output": "\n\n---\n\n".join(owner_errors.get(owner_tid, [])),
            "context_files": context_files,
        })

    return work_items


class Coordinator:
    """Drive the full multi-agent generation pipeline for a single user brief."""

    def __init__(
        self,
        settings: Settings,
        progress: ProgressCallback | None = None,
        transport: Transport | None = None,
    ) -> None:
        """Store configuration, optional GUI progress callback, and optional test transport.

        Args:
            settings: Immutable run configuration loaded via :func:`load_settings`.
            progress: Optional callback invoked on every stage/agent transition.
            transport: Optional :class:`Transport` (such as ``FakeTransport`` for offline tests).
        """
        self.settings = settings
        self.progress = progress
        self.transport = transport

    def _stage_transition(
        self,
        store: RunStore,
        *,
        stage: str,
        agent: str,
        event_state: str,
        message: str,
        run_state: str = "running",
        attempt: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Record a stage transition atomically in status.json, run_log.jsonl, and ProgressEvent."""
        store.set_status(state=run_state, stage=stage, message=message)
        store.logger.log(
            "stage_transition",
            stage=stage,
            agent=agent,
            state=event_state,
            run_state=run_state,
            attempt=attempt,
            message=message,
        )
        emit(
            self.progress,
            ProgressEvent(
                stage=stage,
                agent=agent,
                state=event_state,
                message=message,
                attempt=attempt,
                data=data or {},
            ),
        )

    def _run_full_integration_check(self, store: RunStore, plan: dict) -> dict[str, Any]:
        """Run integration_check and include any missing plan-declared required files."""
        package = str(plan.get("package") or "")
        check = integration_check(store.project_dir, package, self.settings)
        plan_missing = [
            rel
            for rel in required_files(plan)
            if rel not in check["missing_files"] and not (store.project_dir / rel).is_file()
        ]
        if plan_missing:
            check["missing_files"] = [*check["missing_files"], *plan_missing]
            check["ok"] = False
        store.write_json("reports/integration_check.json", check)
        return check

    async def generate(self, brief: str, input_manifest: list[dict]) -> RunResult:
        """Run all pipeline stages and return a :class:`RunResult` without raising StageError.

        Pipeline stages:
            1. ``orchestrator``: ``OrchestratorAgent.plan()`` over its own MCP session.
            2. ``coding``: ``CodingWorkerPool.run_tasks(plan)`` across 2-3 parallel MCP workers.
            3. ``integration``: ``integration_check`` + up to ``max_integration_fixes`` rounds.
            4. ``testing`` / ``test_loop``: ``TestingAgent`` + ``TestFixLoop.run(plan)``.
            5. ``finalize``: ``run_project(..., save=True)`` and final status persistence.

        Args:
            brief: Combined requirement document text submitted by the user.
            input_manifest: Per-document ingestion metadata list.

        Returns:
            :class:`RunResult` with final state (``succeeded``, ``below_threshold``, or ``failed``)
            and unified model usage report.
        """
        store = RunStore.create(self.settings.runs_dir, brief, input_manifest)
        tracker = UsageTracker(store.run_dir)
        owned_transport = GeminiTransport() if self.transport is None else None
        active_transport: Transport = self.transport if self.transport is not None else owned_transport  # type: ignore[assignment]
        llm = InstrumentedLLMClient(
            self.settings,
            tracker,
            logger=store.logger,
            transport=active_transport,
        )

        best_attempt: int | None = None
        pass_rate: float | None = None

        try:
            # --------------------------------------------------------------
            # Stage 1: Orchestrator (brief.md -> build_plan.json/.md)
            # --------------------------------------------------------------
            self._stage_transition(
                store,
                stage="orchestrator",
                agent="orchestrator_agent",
                event_state="started",
                message="Analyzing requirements and building task DAG...",
            )
            try:
                async with ArtifactClient(
                    run_dir=store.run_dir,
                    role="orchestrator",
                    agent_name="orchestrator_agent",
                    logger=store.logger,
                    timeout_s=self.settings.mcp_timeout_s,
                ) as orch_artifacts:
                    orchestrator = OrchestratorAgent(
                        "orchestrator_agent",
                        llm,
                        orch_artifacts,
                        self.settings,
                        store.logger,
                        store.run_id,
                    )
                    plan = await orchestrator.plan()
            except StageError:
                raise
            except (LLMError, HandoffError, ValueError) as exc:
                raise StageError("orchestrator", f"Orchestrator stage failed: {exc}", cause=exc) from exc

            self._stage_transition(
                store,
                stage="orchestrator",
                agent="orchestrator_agent",
                event_state="done",
                message=(
                    f"Published build plan for '{plan.get('project_name', '')}' "
                    f"({len(plan.get('tasks') or [])} tasks)."
                ),
                data={"package": plan.get("package"), "task_count": len(plan.get("tasks") or [])},
            )

            # --------------------------------------------------------------
            # Stage 2: Parallel Coding Workers
            # --------------------------------------------------------------
            pool = CodingWorkerPool(
                settings=self.settings,
                llm=llm,
                store=store,
                progress=self.progress,
            )
            n_workers = pool.worker_count(plan)
            self._stage_transition(
                store,
                stage="coding",
                agent="coordinator",
                event_state="started",
                message=f"Scheduling {len(plan.get('tasks') or [])} tasks across {n_workers} parallel coding workers...",
                data={"worker_count": n_workers},
            )
            await pool.run_tasks(plan)
            self._stage_transition(
                store,
                stage="coding",
                agent="coordinator",
                event_state="done",
                message="All build-plan tasks implemented.",
            )

            # --------------------------------------------------------------
            # Stage 3: Integration Check & Targeted Integration Fixes
            # --------------------------------------------------------------
            self._stage_transition(
                store,
                stage="integration",
                agent="runner",
                event_state="started",
                message="Running compile, import, and example integration checks...",
            )
            check = self._run_full_integration_check(store, plan)
            fix_round = 0
            while not check["ok"] and fix_round < self.settings.max_integration_fixes:
                fix_round += 1
                work_items = _build_integration_work_items(
                    plan, check, store.project_dir, fix_round
                )
                if not work_items:
                    break
                self._stage_transition(
                    store,
                    stage="integration",
                    agent="coordinator",
                    event_state="progress",
                    attempt=fix_round,
                    message=(
                        f"Integration fix round {fix_round}/{self.settings.max_integration_fixes} "
                        f"({len(work_items)} owner task(s))..."
                    ),
                )
                await pool.run_fixes(plan, work_items, stage="integration")
                check = self._run_full_integration_check(store, plan)

            integration_msg = (
                "Integration check passed."
                if check["ok"]
                else f"Integration check completed with remaining warnings after {fix_round} fix round(s)."
            )
            self._stage_transition(
                store,
                stage="integration",
                agent="runner",
                event_state="done",
                message=integration_msg,
                data={"ok": check["ok"], "rounds": fix_round},
            )

            # --------------------------------------------------------------
            # Stage 4 & 5: Testing Agent & Bounded Test-Fix Loop
            # --------------------------------------------------------------
            self._stage_transition(
                store,
                stage="testing",
                agent="testing_agent",
                event_state="started",
                message="Starting testing agent and test-fix loop...",
            )
            try:
                async with ArtifactClient(
                    run_dir=store.run_dir,
                    role="testing",
                    agent_name="testing_agent",
                    logger=store.logger,
                    timeout_s=self.settings.mcp_timeout_s,
                ) as test_artifacts:
                    testing_agent = TestingAgent(
                        "testing_agent",
                        llm,
                        test_artifacts,
                        self.settings,
                        store.logger,
                        store.run_id,
                    )
                    loop = TestFixLoop(
                        settings=self.settings,
                        store=store,
                        testing_agent=testing_agent,
                        pool=pool,
                        progress=self.progress,
                    )
                    outcome = await loop.run(plan)
            except StageError:
                raise
            except (LLMError, HandoffError, ValueError) as exc:
                raise StageError("testing", f"Testing stage failed: {exc}", cause=exc) from exc

            best_attempt = outcome.best_attempt
            pass_rate = outcome.best.pass_rate

            # --------------------------------------------------------------
            # Stage 6: Finalize (run_project with save=True)
            # --------------------------------------------------------------
            self._stage_transition(
                store,
                stage="finalize",
                agent="runner",
                event_state="started",
                attempt=best_attempt,
                message="Running final verification of example.py and pytest suite...",
            )
            exec_res = run_project(store.run_dir, self.settings, save=True)
            pass_rate = exec_res.summary.pass_rate

            final_state = "succeeded" if outcome.met_threshold else "below_threshold"
            if final_state == "succeeded":
                final_msg = (
                    f"Succeeded on attempt {best_attempt}: "
                    f"{exec_res.summary.passed}/{exec_res.summary.collected} tests passing "
                    f"({pass_rate:.0%})."
                )
            else:
                final_msg = (
                    f"Below {self.settings.pass_threshold:.0%} threshold after "
                    f"{self.settings.max_test_retries} retries; restored best attempt "
                    f"{best_attempt} ({exec_res.summary.passed}/{exec_res.summary.collected} "
                    f"passing, {pass_rate:.0%})."
                )

            store.set_status(
                state=final_state,
                stage="finalize",
                message=final_msg,
                best_attempt=best_attempt,
                pass_rate=pass_rate,
                example_exit_code=exec_res.example.exit_code,
                execution_exit_code=exec_res.exit_code,
            )
            store.logger.log(
                "run_completed",
                state=final_state,
                best_attempt=best_attempt,
                pass_rate=pass_rate,
                execution_exit_code=exec_res.exit_code,
            )
            emit(
                self.progress,
                ProgressEvent(
                    stage="finalize",
                    agent="runner",
                    state="done",
                    message=final_msg,
                    attempt=best_attempt,
                    data={"exit_code": exec_res.exit_code, "pass_rate": pass_rate},
                ),
            )
            emit(
                self.progress,
                ProgressEvent(
                    stage="finalize",
                    agent="coordinator",
                    state="done",
                    message=final_msg,
                    attempt=best_attempt,
                    data={
                        "state": final_state,
                        "best_attempt": best_attempt,
                        "pass_rate": pass_rate,
                        "exit_code": exec_res.exit_code,
                    },
                ),
            )
            tracker.flush()
            return RunResult(
                run_id=store.run_id,
                state=final_state,
                failed_stage=None,
                message=final_msg,
                best_attempt=best_attempt,
                pass_rate=pass_rate,
                usage=tracker.usage_report(),
                partial_usage=tracker.is_partial(),
            )

        except StageError as exc:
            # Recover best_attempt / pass_rate if test_loop saved an interrupted summary.
            loop_summary = store.read_json("reports/test_loop_summary.json", {})
            if isinstance(loop_summary, dict):
                if best_attempt is None and isinstance(loop_summary.get("best_attempt"), int):
                    best_attempt = loop_summary["best_attempt"]
                hist = loop_summary.get("history")
                if pass_rate is None and isinstance(hist, list) and best_attempt is not None:
                    for item in hist:
                        if isinstance(item, dict) and item.get("attempt") == best_attempt:
                            raw_pr = item.get("pass_rate")
                            if isinstance(raw_pr, (int, float)):
                                pass_rate = float(raw_pr)
                            break

            store.set_status(
                state="failed",
                stage=exc.stage,
                failed_stage=exc.stage,
                message=exc.message,
                best_attempt=best_attempt,
                pass_rate=pass_rate,
            )
            store.logger.log(
                "run_failed",
                stage=exc.stage,
                failed_stage=exc.stage,
                message=exc.message,
            )
            emit(
                self.progress,
                ProgressEvent(
                    stage=exc.stage,
                    agent="coordinator",
                    state="failed",
                    message=exc.message,
                    attempt=best_attempt,
                    data={"failed_stage": exc.stage},
                ),
            )
            tracker.flush()
            return RunResult(
                run_id=store.run_id,
                state="failed",
                failed_stage=exc.stage,
                message=exc.message,
                best_attempt=best_attempt,
                pass_rate=pass_rate,
                usage=tracker.usage_report(),
                partial_usage=tracker.is_partial(),
            )
        finally:
            tracker.flush()
            if owned_transport is not None:
                await owned_transport.aclose()

    def generate_sync(self, brief: str, input_manifest: list[dict]) -> RunResult:
        """Synchronous wrapper around :meth:`generate` for Streamlit and CLI callers.

        Args:
            brief: Combined requirement brief text.
            input_manifest: Document ingestion manifest list.

        Returns:
            :class:`RunResult` from :meth:`generate`.
        """
        return asyncio.run(self.generate(brief, input_manifest))
