# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/test_loop.py — Grade generated suites, route repairs and restore the best project.
"""Coordinate bounded, evidence-based repairs across the testing agent and coding workers."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Collection
from dataclasses import asdict, dataclass

from ai_coder.agents.testing_agent import TestingAgent
from ai_coder.code_inspect import audit_tests, extract_public_interface
from ai_coder.config import Settings
from ai_coder.events import ProgressCallback, ProgressEvent, StageError, emit
from ai_coder.plan_schema import PROJECT_TEST_SCRIPT, file_owner
from ai_coder.run_store import RunStore
from ai_coder.runner import TestSummary, count_tests, run_tests, valid_suite
from ai_coder.worker_pool import CodingWorkerPool


@dataclass
class AttemptRecord:
    """Persist the score and provenance of one measured application-and-suite snapshot."""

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
    """Expose the retained snapshot and the complete measured history to the coordinator."""

    best_attempt: int
    best: AttemptRecord
    history: list[AttemptRecord]
    met_threshold: bool


class TestFixLoop:
    """Measure each revision and route only confirmed application defects to its file owners."""

    def __init__(self, *, settings: Settings, store: RunStore, testing_agent: TestingAgent,
                 pool: CodingWorkerPool, progress: ProgressCallback | None = None) -> None:
        """Bind the testing session, worker pool and persistence for this run."""
        self.settings = settings
        self.store = store
        self.testing_agent = testing_agent
        self.pool = pool
        self.progress = progress
        self.max_retries = max(0, min(3, settings.max_test_retries))

    def _event(self, message: str, attempt_no: int, *, agent: str = "testing_agent",
               stage: str = "test_loop", state: str = "progress", **data: object) -> None:
        """Keep the run log and progress listener in sync at each observable step."""
        event = ProgressEvent(stage, agent, state, message, attempt_no, data)
        self.store.logger.log("test_loop_progress", **asdict(event))
        emit(self.progress, event)

    async def _prepare(self, plan: dict) -> None:
        """Write the initial suite and give the writer bounded chances to complete it."""
        project = self.store.project_dir
        implemented = extract_public_interface(project, plan["package"])
        self._event("Writing the initial pytest suite", 0, stage="testing", state="started")
        await self.testing_agent.write_suite(plan, implemented)

        # Count real collected cases, including parametrization, before requesting more.
        self._event("Collecting the generated tests", 0, stage="testing", agent="runner")
        current = await asyncio.to_thread(count_tests, project, self.settings.pytest_timeout_s)
        for _ in range(2):
            missing = self.settings.min_tests - current
            if missing <= 0:
                break
            self._event(f"Collected {current} tests. Requesting {missing} more", 0, stage="testing")
            await self.testing_agent.extend_suite(plan, implemented, current, missing, [])
            current = await asyncio.to_thread(count_tests, project, self.settings.pytest_timeout_s)

        # Audit repairs get their own round even if the suite already has enough cases.
        self._event("Auditing generated test assertions and dependencies", 0, stage="testing")
        problems = audit_tests(project, dependencies=plan.get("dependencies", []))
        if problems:
            self._event(f"Requesting repairs for {len(problems)} audit findings", 0, stage="testing")
            await self.testing_agent.extend_suite(
                plan, implemented, current, max(0, self.settings.min_tests - current), problems,
            )

    async def _measure(self, attempt: int, counts: dict,
                       dependencies: Collection[str]) -> tuple[AttemptRecord, TestSummary]:
        """Run pytest and snapshot the exact suite that produced its recorded score."""
        label = f"attempt_{attempt}"
        self._event(f"Running pytest for attempt {attempt}", attempt, agent="runner")
        command = asyncio.create_task(asyncio.to_thread(
            run_tests, self.store.project_dir, self.store.reports_dir / f"junit_{label}.xml",
            self.settings.pytest_timeout_s,
        ))
        try:
            result, summary = await asyncio.shield(command)
        except asyncio.CancelledError:
            # A cancelled await cannot stop a subprocess in a thread. Let the bounded
            # command release its files before the retry handler restores the project.
            await asyncio.gather(command, return_exceptions=True)
            raise

        # A partial run (collection error, interruption or timeout) cannot establish a grade.
        # Ordinary test failures give pytest exit code 1 and can still meet an 80% threshold.
        problems = audit_tests(self.store.project_dir, dependencies=dependencies)
        record = AttemptRecord(
            attempt=attempt, collected=summary.collected, passed=summary.passed,
            failed=summary.failed, errors=summary.errors, pass_rate=summary.pass_rate,
            valid_suite=valid_suite(result, summary, self.settings.min_tests, problems),
            triage_counts=counts, snapshot_label=label,
        )

        # Save code and tests together before publishing a record that refers to them.
        self.store.snapshot_project(label)
        self.store.write_json(f"reports/test_{label}.json", {
            **asdict(record), "skipped": summary.skipped, "failures": summary.failures,
            "audit_problems": problems, "command": asdict(result),
        })
        message = (f"Attempt {attempt}/{self.max_retries}: {summary.passed}/{summary.collected} "
                   f"passing ({summary.pass_rate:.0%})")
        if counts:
            message += " — " + ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items()))
        self._event(message, attempt, agent="runner", **asdict(record))
        return record, summary

    def _work_items(self, plan: dict, verdicts: list[dict], summary: TestSummary,
                    attempt: int) -> list[dict]:
        """Group confirmed defects by their plan owner and attach only relevant failure output."""
        tasks = {task["id"]: task for task in plan["tasks"]}
        failures = {failure["test_id"]: failure for failure in summary.failures}
        modules = [item["module"] for item in plan["public_interface"]]
        groups: dict[str, list[dict]] = {}
        for verdict in verdicts:
            if verdict["classification"] != "APP_BUG":
                continue
            owner = file_owner(plan, verdict["target_file"])
            if owner is None:
                self._event(f"No task owns {verdict['target_file']}. Retaining the report.", attempt,
                            test_id=verdict["test_id"])
                continue
            groups.setdefault(owner, []).append(verdict)

        items = []
        for owner, reports in groups.items():
            # The owner can edit its task files. Other interface modules and tests are evidence.
            files = tasks[owner]["files"]
            test_files = [v["test_id"].partition("::")[0] for v in reports]
            context = [p for p in dict.fromkeys([*modules, *test_files]) if p not in files]
            traces = [failures[v["test_id"]] for v in reports]
            items.append({
                "id": f"attempt_{attempt}_{owner}", "kind": "app_bug", "files": files,
                "reports": reports, "context_files": context,
                "error_output": "\n\n".join(
                    f"{f['test_id']}: {f['message']}\n{f['traceback']}" for f in traces
                ),
            })
        return items

    def _meets(self, record: AttemptRecord, require_all: bool = False) -> bool:
        """Apply the configurable pass threshold only to complete, audited suites."""
        threshold = 1.0 if require_all else self.settings.pass_threshold
        return record.valid_suite and record.pass_rate >= threshold

    def _finish(self, history: list[AttemptRecord], totals: Counter[str],
                interrupted: str | None = None, *, require_all: bool = False) -> LoopOutcome:
        """Restore and report the best measured app and suite, including after partial edits."""
        best = max(history, key=lambda r: (r.valid_suite, r.pass_rate, r.passed, r.attempt))
        if interrupted is not None or best.attempt != history[-1].attempt:
            self._event(f"Restoring snapshot {best.snapshot_label}", best.attempt, agent="coordinator")
            self.store.restore_snapshot(best.snapshot_label)
        outcome = LoopOutcome(best.attempt, best, history, self._meets(best, require_all))
        report = {
            "history": [asdict(r) for r in history], "best_attempt": best.attempt,
            "met_threshold": outcome.met_threshold, "threshold": 1.0 if require_all else self.settings.pass_threshold,
            "max_retries": self.max_retries, "triage_totals": dict(totals),
        }
        if interrupted is not None:
            report["interrupted"] = interrupted
        self.store.write_json("reports/test_loop_summary.json", report)
        self._event(f"Retained attempt {best.attempt} ({best.pass_rate:.0%} passing)", best.attempt,
                    agent="coordinator", state="failed" if interrupted else "done")
        return outcome

    async def run(self, plan: dict) -> LoopOutcome:
        """Run attempt zero and at most three measured repairs, preserving the best on failure.

        Args:
            plan: Validated build plan with the public interface and task ownership.

        Returns:
            The retained score and chronological attempt records.

        Raises:
            StageError: Suite generation failed, or a retry stopped after restoring the best.
        """
        dependencies = plan.get("dependencies", [])
        require_all = file_owner(plan, PROJECT_TEST_SCRIPT) is not None
        # Establish a measured baseline before allowing either agent to edit a failed project.
        try:
            await self._prepare(plan)
            record, summary = await self._measure(0, {}, dependencies)
        except Exception as exc:
            raise StageError("testing", f"Initial suite failed: {exc}", cause=exc) from exc
        history = [record]
        past_verdicts: list[dict] = []
        disputes: list[dict] = []
        totals: Counter[str] = Counter()

        try:
            for attempt in range(1, self.max_retries + 1):
                if self._meets(record, require_all):
                    break
                # Reinspect the current app: a previous coding fix may have changed its API.
                self._event("Triaging failures against the requirements", attempt)
                implemented = extract_public_interface(self.store.project_dir, plan["package"])
                if not record.valid_suite and not summary.failures:
                    report = self.store.read_json(f"reports/test_{record.snapshot_label}.json")
                    problems = report["audit_problems"]
                    command = report["command"]
                    if command["exit_code"] not in (0, 1) or not summary.has_junit_report:
                        problems = [*problems, {"problem": (
                            f'Pytest exited {command["exit_code"]}; timed out: {command["timed_out"]}; '
                            f'JUnit report: {summary.has_junit_report}. '
                            + (command["stderr"] or command["stdout"])[-4000:]
                        )}]
                    await self.testing_agent.extend_suite(
                        plan, implemented, record.collected,
                        max(0, self.settings.min_tests - record.collected), problems,
                    )
                    verdicts = []
                else:
                    triage = await self.testing_agent.triage(
                        plan, implemented, summary, attempt, past_verdicts, disputes,
                    )
                    verdicts = triage["verdicts"]
                counts = Counter(v["classification"] for v in verdicts)
                totals.update(counts)
                past_verdicts.extend({**v, "attempt": attempt} for v in verdicts)

                # Test-side updates have already been audited and applied by the testing agent.
                items = self._work_items(plan, verdicts, summary, attempt)
                disputes = []
                if items:
                    self._event(f"Routing application defects to {len(items)} owner task(s)", attempt)
                    fixes = await self.pool.run_fixes(plan, items, stage="test_loop")
                    disputes = [d for fix in fixes for d in fix["disputes"]]

                # Only completed, scored repairs enter the history used for best selection.
                record, summary = await self._measure(attempt, dict(counts), dependencies)
                history.append(record)
        except asyncio.CancelledError:
            self._finish(history, totals, interrupted="test_loop", require_all=require_all)
            raise
        except Exception as exc:
            # Even the latest measured snapshot can differ from a half-written retry.
            stage = exc.stage if isinstance(exc, StageError) else "test_loop"
            self._finish(history, totals, interrupted=stage, require_all=require_all)
            raise StageError("test_loop", f"Test repair interrupted: {exc}", cause=exc) from exc

        return self._finish(history, totals, require_all=require_all)
