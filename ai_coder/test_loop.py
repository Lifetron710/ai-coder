# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/test_loop.py — Bounded test-fix loop with failure triage and best-snapshot recovery.
"""Orchestrate pytest suite generation, APP_BUG vs TEST_BUG triage, parallel repairs, and rollback."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from ai_coder.agents.testing_agent import TestingAgent
from ai_coder.code_inspect import audit_tests, extract_public_interface
from ai_coder.config import Settings
from ai_coder.events import ProgressCallback, ProgressEvent, StageError, emit
from ai_coder.llm_client import LLMError
from ai_coder.mcp_client import HandoffError
from ai_coder.plan_schema import file_owner
from ai_coder.run_store import RunStore
from ai_coder.runner import TestSummary, count_tests, run_tests
from ai_coder.worker_pool import CodingWorkerPool


@dataclass
class AttemptRecord:
    """Metrics and snapshot metadata recorded for a single pytest execution attempt."""

    attempt: int
    collected: int
    passed: int
    failed: int
    errors: int
    pass_rate: float
    valid_suite: bool
    triage_counts: dict
    snapshot_label: str


@dataclass
class LoopOutcome:
    """Final outcome of the bounded test-fix loop, including full attempt history."""

    best_attempt: int
    best: AttemptRecord
    history: list[AttemptRecord]
    met_threshold: bool


def select_best_attempt(history: list[AttemptRecord]) -> AttemptRecord:
    """Select the strongest attempt from history.

    Preference order (highest wins):
        1. ``valid_suite`` is True (collected >= min_tests and zero static audit problems).
        2. Highest ``pass_rate`` (passed / collected).
        3. Most ``passed`` test cases in absolute count.
        4. Latest ``attempt`` index (ties favor the newest repair state).

    Args:
        history: Non-empty chronological list of :class:`AttemptRecord` entries.

    Returns:
        The winning :class:`AttemptRecord`.
    """
    if not history:
        raise ValueError("Cannot select best attempt from an empty history.")
    return max(
        history,
        key=lambda r: (r.valid_suite, r.pass_rate, r.passed, r.attempt),
    )


class TestFixLoop:
    """Run initial pytest generation plus up to ``max_test_retries`` triaged repair rounds."""

    __test__ = False

    def __init__(
        self,
        *,
        settings: Settings,
        store: RunStore,
        testing_agent: TestingAgent,
        pool: CodingWorkerPool,
        progress: ProgressCallback | None = None,
    ) -> None:
        """Bind loop dependencies for one run.

        Args:
            settings: Run configuration (``min_tests``, ``pass_threshold``, ``max_test_retries``).
            store: :class:`RunStore` used for snapshots and ``reports/`` JSON persistence.
            testing_agent: Open MCP-backed :class:`TestingAgent` instance.
            pool: :class:`CodingWorkerPool` for parallel ``APP_BUG`` repairs.
            progress: Optional GUI/CLI progress listener.
        """
        self.settings = settings
        self.store = store
        self.testing_agent = testing_agent
        self.pool = pool
        self.progress = progress

    def _meets_threshold(self, record: AttemptRecord) -> bool:
        """Return True iff the suite is valid and meets or exceeds pass_threshold (80%)."""
        return record.valid_suite and record.pass_rate >= self.settings.pass_threshold

    def _emit(
        self,
        *,
        stage: str,
        agent: str,
        state: str,
        message: str,
        attempt: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Publish a structured ProgressEvent and record a matching run_log entry."""
        self.store.logger.log(
            "test_loop_event",
            stage=stage,
            agent=agent,
            state=state,
            attempt=attempt,
            message=message,
        )
        emit(
            self.progress,
            ProgressEvent(
                stage=stage,
                agent=agent,
                state=state,
                message=message,
                attempt=attempt,
                data=data or {},
            ),
        )

    def _build_app_bug_work_items(
        self,
        plan: dict,
        app_bugs: list[dict],
        summary: TestSummary,
        retry_num: int,
    ) -> list[dict]:
        """Group APP_BUG triage verdicts by owning build-plan task into CodingWorkerPool items.

        Only ``APP_BUG`` verdicts are passed here — ``TEST_BUG`` and ``AMBIGUOUS`` issues
        are handled exclusively on the test side so ``coding_agent`` never chases a
        hallucinated or flawed test expectation.
        """
        if not app_bugs:
            return []

        tasks = [t for t in (plan.get("tasks") or []) if isinstance(t, dict) and "id" in t]
        tasks_by_id: dict[str, dict] = {str(t["id"]): t for t in tasks}
        fallback_tid = str(tasks[0]["id"]) if tasks else "T1"

        interface_modules = [
            str(item["module"])
            for item in (plan.get("public_interface") or [])
            if isinstance(item, dict) and isinstance(item.get("module"), str)
        ]
        failures_by_id = {str(f.get("test_id", "")): f for f in summary.failures}

        grouped: dict[str, list[dict]] = {}
        extra_targets: dict[str, list[str]] = {}
        for bug in app_bugs:
            target_file = str(bug.get("target_file") or "").strip()
            owner_tid = file_owner(plan, target_file) if target_file else None
            if owner_tid is None or owner_tid not in tasks_by_id:
                owner_tid = fallback_tid
                if target_file:
                    extra_targets.setdefault(owner_tid, []).append(target_file)
            grouped.setdefault(owner_tid, []).append(bug)

        work_items: list[dict] = []
        for owner_tid, reports in grouped.items():
            owner_task = tasks_by_id.get(owner_tid, {})
            owned_files = list(dict.fromkeys([
                *(owner_task.get("files") or []),
                *extra_targets.get(owner_tid, []),
            ]))
            owned_set = set(owned_files)

            # Attach interface modules plus the failing test files as read-only evidence.
            failing_test_files: list[str] = []
            error_blocks: list[str] = []
            for verdict in reports:
                tid = str(verdict.get("test_id") or "")
                test_file = tid.split("::", 1)[0]
                if test_file.startswith("tests/"):
                    failing_test_files.append(test_file)
                fail_detail = failures_by_id.get(tid)
                if fail_detail:
                    block = (
                        f"[{fail_detail.get('kind', 'failure').upper()}] {tid}: "
                        f"{fail_detail.get('message', '')}\n{fail_detail.get('traceback', '')}"
                    ).strip()
                    error_blocks.append(block)

            context_files = [
                path
                for path in dict.fromkeys([*interface_modules, *failing_test_files])
                if path not in owned_set
            ]

            work_items.append({
                "id": f"retry_{retry_num}_{owner_tid}",
                "kind": "app_bug",
                "files": owned_files,
                "reports": reports,
                "error_output": "\n\n".join(error_blocks),
                "context_files": context_files,
            })

        return work_items

    def _write_summary(
        self,
        *,
        history: list[AttemptRecord],
        best: AttemptRecord | None,
        met_threshold: bool,
        retries_used: int,
        triage_totals: dict[str, int],
        interrupted: str | None = None,
    ) -> None:
        """Persist ``reports/test_loop_summary.json`` with full history and triage counts."""
        payload: dict[str, Any] = {
            "history": [asdict(r) for r in history],
            "best_attempt": best.attempt if best is not None else None,
            "met_threshold": met_threshold,
            "threshold": self.settings.pass_threshold,
            "min_tests": self.settings.min_tests,
            "max_retries": self.settings.max_test_retries,
            "retries_used": retries_used,
            "triage_totals": dict(triage_totals),
        }
        if interrupted is not None:
            payload["interrupted"] = interrupted
        self.store.write_json("reports/test_loop_summary.json", payload)

    async def run(self, plan: dict) -> LoopOutcome:
        """Execute attempt 0 suite creation followed by up to ``max_test_retries`` repair rounds.

        Steps:
            1. Attempt 0: ``write_suite`` -> ``count_tests`` -> up to 2 ``extend_suite`` calls
               if count < ``min_tests`` -> 1 ``extend_suite`` call if ``audit_tests`` flags
               issues -> ``run_tests`` -> snapshot ``attempt_0`` -> ``reports/test_attempt_0.json``.
            2. Retry loop (up to ``max_test_retries``, default 3) while threshold not met:
               ``triage`` -> route ONLY ``APP_BUG`` verdicts to ``CodingWorkerPool.run_fixes``
               grouped by file owner -> collect ``disputes`` for next triage -> ``run_tests``
               -> snapshot ``attempt_<n>`` -> ``reports/test_attempt_<n>.json``.
            3. Select best attempt across ``history``; if not the latest, restore its snapshot
               so application source and tests stay mutually consistent.
            4. Write ``reports/test_loop_summary.json`` and return :class:`LoopOutcome`.

        Args:
            plan: Validated ``build_plan.json`` dictionary.

        Returns:
            :class:`LoopOutcome` describing the restored/retained best attempt and history.

        Raises:
            StageError: With stage ``"testing"`` if attempt 0 fails before any snapshot, or
                stage ``"test_loop"`` if an LLM/MCP/worker error interrupts a retry (after
                restoring the best snapshot so far and saving the interrupted summary).
        """
        package = str(plan.get("package") or "")
        history: list[AttemptRecord] = []
        triage_totals: dict[str, int] = {
            "APP_BUG": 0,
            "TEST_BUG": 0,
            "ENVIRONMENT": 0,
            "AMBIGUOUS": 0,
        }
        triage_history: list[dict] = []
        disputes: list[dict] = []
        retries = 0

        # ------------------------------------------------------------------
        # Attempt 0: Generate initial suite, enforce min_tests & static audit
        # ------------------------------------------------------------------
        try:
            self._emit(
                stage="testing",
                agent="testing_agent",
                state="started",
                attempt=0,
                message="Writing initial pytest suite...",
            )
            implemented = extract_public_interface(self.store.project_dir, package)
            await self.testing_agent.write_suite(plan, implemented)

            # Ensure at least min_tests runnable cases (up to 2 extend_suite calls).
            collected_count = count_tests(self.store.project_dir, self.settings.pytest_timeout_s)
            extend_calls = 0
            while collected_count < self.settings.min_tests and extend_calls < 2:
                extend_calls += 1
                audit_probs = audit_tests(self.store.project_dir)
                self._emit(
                    stage="testing",
                    agent="testing_agent",
                    state="progress",
                    attempt=0,
                    message=(
                        f"Collected {collected_count}/{self.settings.min_tests} tests; "
                        f"extending suite ({extend_calls}/2)..."
                    ),
                )
                await self.testing_agent.extend_suite(
                    plan, implemented, collected_count, self.settings.min_tests, audit_probs
                )
                collected_count = count_tests(self.store.project_dir, self.settings.pytest_timeout_s)

            # If static AST audit flags any banned constructs or tautologies, run one repair pass.
            audit_probs = audit_tests(self.store.project_dir)
            if audit_probs:
                self._emit(
                    stage="testing",
                    agent="testing_agent",
                    state="progress",
                    attempt=0,
                    message=f"Repairing {len(audit_probs)} static test audit issue(s)...",
                )
                await self.testing_agent.extend_suite(
                    plan,
                    implemented,
                    collected_count,
                    max(collected_count, self.settings.min_tests),
                    audit_probs,
                )

            # Execute attempt 0 and snapshot both app and tests together.
            junit_0 = self.store.reports_dir / "junit_attempt_0.xml"
            cmd_res, summary = run_tests(
                self.store.project_dir, junit_0, self.settings.pytest_timeout_s
            )
            audit_probs = audit_tests(self.store.project_dir)
            valid_suite = summary.collected >= self.settings.min_tests and len(audit_probs) == 0

            snapshot_label = "attempt_0"
            self.store.snapshot_project(snapshot_label)
            record = AttemptRecord(
                attempt=0,
                collected=summary.collected,
                passed=summary.passed,
                failed=summary.failed,
                errors=summary.errors,
                pass_rate=summary.pass_rate,
                valid_suite=valid_suite,
                triage_counts={},
                snapshot_label=snapshot_label,
            )
            history.append(record)
            self.store.write_json(
                "reports/test_attempt_0.json",
                {
                    "record": asdict(record),
                    "summary": asdict(summary),
                    "command": asdict(cmd_res),
                    "audit_problems": audit_probs,
                },
            )
            self._emit(
                stage="testing",
                agent="testing_agent",
                state="done",
                attempt=0,
                message=(
                    f"Attempt 0/{self.settings.max_test_retries}: "
                    f"{record.passed}/{record.collected} passing ({record.pass_rate:.0%})"
                ),
                data={
                    "collected": record.collected,
                    "passed": record.passed,
                    "pass_rate": record.pass_rate,
                    "valid_suite": record.valid_suite,
                },
            )
        except StageError as exc:
            self._write_summary(
                history=history,
                best=None,
                met_threshold=False,
                retries_used=0,
                triage_totals=triage_totals,
                interrupted=exc.stage,
            )
            raise
        except (LLMError, HandoffError, ValueError) as exc:
            self._write_summary(
                history=history,
                best=None,
                met_threshold=False,
                retries_used=0,
                triage_totals=triage_totals,
                interrupted="testing",
            )
            raise StageError("testing", f"Initial test suite generation failed: {exc}", cause=exc) from exc

        # ------------------------------------------------------------------
        # Bounded Triage + Repair Retries (1 .. max_test_retries)
        # ------------------------------------------------------------------
        while not self._meets_threshold(record) and retries < self.settings.max_test_retries:
            retries += 1
            try:
                self._emit(
                    stage="test_loop",
                    agent="testing_agent",
                    state="started",
                    attempt=retries,
                    message=f"Triaging failures for retry {retries}/{self.settings.max_test_retries}...",
                )
                implemented = extract_public_interface(self.store.project_dir, package)

                # If the suite is invalid (too few tests or remaining audit issues) and has no
                # runtime failures to triage, invoke extend_suite so it can reach validity.
                if not summary.failures and not record.valid_suite:
                    await self.testing_agent.extend_suite(
                        plan,
                        implemented,
                        summary.collected,
                        self.settings.min_tests,
                        audit_probs,
                    )
                    verdicts: list[dict] = []
                else:
                    triage_out = await self.testing_agent.triage(
                        plan,
                        implemented,
                        summary,
                        retries,
                        triage_history,
                        disputes,
                    )
                    verdicts = list(triage_out.get("verdicts") or [])

                # Tally triage classifications for telemetry and history tracking.
                round_counts: dict[str, int] = {
                    "APP_BUG": 0,
                    "TEST_BUG": 0,
                    "ENVIRONMENT": 0,
                    "AMBIGUOUS": 0,
                }
                for v in verdicts:
                    cls_name = str(v.get("classification") or "")
                    round_counts[cls_name] = round_counts.get(cls_name, 0) + 1
                    triage_totals[cls_name] = triage_totals.get(cls_name, 0) + 1
                    triage_history.append({
                        "attempt": retries,
                        "test_id": v.get("test_id"),
                        "classification": cls_name,
                        "confidence": v.get("confidence"),
                        "target_file": v.get("target_file"),
                    })

                # Route ONLY APP_BUG verdicts to coding_agent workers, grouped by file owner.
                app_bugs = [v for v in verdicts if v.get("classification") == "APP_BUG"]
                work_items = self._build_app_bug_work_items(plan, app_bugs, summary, retries)

                if work_items:
                    self._emit(
                        stage="test_loop",
                        agent="coordinator",
                        state="progress",
                        attempt=retries,
                        message=(
                            f"Retry {retries}/{self.settings.max_test_retries}: dispatching "
                            f"{len(app_bugs)} APP_BUG(s) across {len(work_items)} owner task(s)..."
                        ),
                        data={"triage_counts": round_counts, "work_items": len(work_items)},
                    )
                    fix_outcomes = await self.pool.run_fixes(plan, work_items, stage="test_loop")
                    disputes = [
                        dispute
                        for outcome in fix_outcomes
                        for dispute in (outcome.get("disputes") or [])
                        if isinstance(dispute, dict)
                    ]
                else:
                    disputes = []

                # Re-run the test suite and snapshot the resulting project + tests state.
                junit_n = self.store.reports_dir / f"junit_attempt_{retries}.xml"
                cmd_res, summary = run_tests(
                    self.store.project_dir, junit_n, self.settings.pytest_timeout_s
                )
                audit_probs = audit_tests(self.store.project_dir)
                valid_suite = summary.collected >= self.settings.min_tests and len(audit_probs) == 0

                snapshot_label = f"attempt_{retries}"
                self.store.snapshot_project(snapshot_label)
                record = AttemptRecord(
                    attempt=retries,
                    collected=summary.collected,
                    passed=summary.passed,
                    failed=summary.failed,
                    errors=summary.errors,
                    pass_rate=summary.pass_rate,
                    valid_suite=valid_suite,
                    triage_counts=round_counts,
                    snapshot_label=snapshot_label,
                )
                history.append(record)
                self.store.write_json(
                    f"reports/test_attempt_{retries}.json",
                    {
                        "record": asdict(record),
                        "summary": asdict(summary),
                        "command": asdict(cmd_res),
                        "audit_problems": audit_probs,
                        "disputes": disputes,
                    },
                )

                triage_parts = [
                    f"{cnt} {label}"
                    for label in ("APP_BUG", "TEST_BUG", "AMBIGUOUS", "ENVIRONMENT")
                    if (cnt := round_counts.get(label, 0)) > 0
                ]
                triage_suffix = f" — {', '.join(triage_parts)}" if triage_parts else ""
                self._emit(
                    stage="test_loop",
                    agent="runner",
                    state="progress",
                    attempt=retries,
                    message=(
                        f"Attempt {retries}/{self.settings.max_test_retries}: "
                        f"{record.passed}/{record.collected} passing "
                        f"({record.pass_rate:.0%}){triage_suffix}"
                    ),
                    data={
                        "collected": record.collected,
                        "passed": record.passed,
                        "pass_rate": record.pass_rate,
                        "valid_suite": record.valid_suite,
                        "triage_counts": round_counts,
                    },
                )
            except (LLMError, HandoffError, StageError, ValueError) as exc:
                # Restore the best completed snapshot so project/ stays runnable even on failure.
                best_so_far = select_best_attempt(history)
                self.store.restore_snapshot(best_so_far.snapshot_label)
                interrupted_stage = exc.stage if isinstance(exc, StageError) else "test_loop"
                self._write_summary(
                    history=history,
                    best=best_so_far,
                    met_threshold=self._meets_threshold(best_so_far),
                    retries_used=retries,
                    triage_totals=triage_totals,
                    interrupted=interrupted_stage,
                )
                self._emit(
                    stage="test_loop",
                    agent="testing_agent",
                    state="failed",
                    attempt=retries,
                    message=f"Test-fix loop interrupted at retry {retries}: {exc}",
                )
                cause = exc.cause if isinstance(exc, StageError) and exc.cause else exc
                raise StageError(
                    "test_loop",
                    f"Test-fix loop stopped during retry {retries}: {exc}",
                    cause=cause,
                ) from exc

        # ------------------------------------------------------------------
        # Best-so-far Selection & Snapshot Rollback
        # ------------------------------------------------------------------
        best = select_best_attempt(history)
        if best.attempt != history[-1].attempt:
            # Restore app and tests together from the strongest attempt snapshot.
            self.store.restore_snapshot(best.snapshot_label)
            self.store.logger.log(
                "best_snapshot_restored",
                best_attempt=best.attempt,
                latest_attempt=history[-1].attempt,
                snapshot_label=best.snapshot_label,
                pass_rate=best.pass_rate,
            )

        met_threshold = self._meets_threshold(best)
        self._write_summary(
            history=history,
            best=best,
            met_threshold=met_threshold,
            retries_used=retries,
            triage_totals=triage_totals,
        )
        self._emit(
            stage="test_loop",
            agent="testing_agent",
            state="done",
            attempt=best.attempt,
            message=(
                f"Test loop finished: best attempt {best.attempt} with "
                f"{best.passed}/{best.collected} passing ({best.pass_rate:.0%}, "
                f"threshold met: {met_threshold})"
            ),
            data={
                "best_attempt": best.attempt,
                "met_threshold": met_threshold,
                "pass_rate": best.pass_rate,
            },
        )
        return LoopOutcome(
            best_attempt=best.attempt,
            best=best,
            history=history,
            met_threshold=met_threshold,
        )
