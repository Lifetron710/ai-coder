# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/worker_pool.py — Dynamic parallel coding worker pool over task DAG and fix items.
"""Manage 2-3 parallel CodingAgent workers, each with its own MCP subprocess."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any

from ai_coder.agents.coding_agent import CodingAgent
from ai_coder.config import Settings
from ai_coder.events import ProgressCallback, ProgressEvent, StageError, emit
from ai_coder.llm_client import InstrumentedLLMClient
from ai_coder.mcp_client import ArtifactClient
from ai_coder.plan_schema import task_waves
from ai_coder.run_store import RunStore


def _merge_overlapping_work_items(work_items: list[dict]) -> list[dict]:
    """Merge fix work items that share any target file so file writes stay serialized.

    Items with disjoint target files remain separate and run in parallel.
    Connected components are computed over shared files so transitive overlaps
    (A shares with B, B shares with C) are merged into a single work item.

    Args:
        work_items: List of fix work_item dicts from integration check or test triage.

    Returns:
        List of merged work_item dicts with pairwise-disjoint 'files' lists.
    """
    n = len(work_items)
    if n <= 1:
        return [dict(item) for item in work_items]

    parent = list(range(n))

    def _find(idx: int) -> int:
        while parent[idx] != idx:
            parent[idx] = parent[parent[idx]]
            idx = parent[idx]
        return idx

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    file_to_first_idx: dict[str, int] = {}
    for idx, item in enumerate(work_items):
        for fpath in item.get("files") or []:
            if fpath in file_to_first_idx:
                _union(file_to_first_idx[fpath], idx)
            else:
                file_to_first_idx[fpath] = idx

    groups: dict[int, list[dict]] = {}
    for idx, item in enumerate(work_items):
        root = _find(idx)
        groups.setdefault(root, []).append(item)

    merged: list[dict] = []
    for root in sorted(groups):
        group = groups[root]
        if len(group) == 1:
            merged.append(dict(group[0]))
            continue

        ids = [str(it.get("id", f"item_{i}")) for i, it in enumerate(group)]
        files: list[str] = []
        seen_files: set[str] = set()
        reports: list[dict] = []
        error_parts: list[str] = []
        raw_context: list[str] = []

        for it in group:
            for fpath in it.get("files") or []:
                if fpath not in seen_files:
                    seen_files.add(fpath)
                    files.append(fpath)
            reports.extend(it.get("reports") or [])
            err = (it.get("error_output") or "").strip()
            if err:
                error_parts.append(err)
            raw_context.extend(it.get("context_files") or [])

        context_files = [p for p in dict.fromkeys(raw_context) if p not in seen_files]
        kind = (
            "integration"
            if any(it.get("kind") == "integration" for it in group)
            else str(group[0].get("kind", "app_bug"))
        )
        merged.append({
            "id": "+".join(ids),
            "kind": kind,
            "files": files,
            "reports": reports,
            "error_output": "\n\n---\n\n".join(error_parts),
            "context_files": context_files,
        })
    return merged


class CodingWorkerPool:
    """Coordinate 2-3 parallel CodingAgent workers sharing one instrumented LLM client."""

    def __init__(
        self,
        *,
        settings: Settings,
        llm: InstrumentedLLMClient,
        store: RunStore,
        progress: ProgressCallback | None = None,
    ) -> None:
        """Bind pool settings, shared LLM client, run store, and optional progress callback.

        Args:
            settings: Immutable run configuration (controls min/max workers and timeouts).
            llm: Shared InstrumentedLLMClient used by every worker for unified usage tracking.
            store: RunStore for persisting reports/task_assignments.json and logging.
            progress: Optional callback receiving ProgressEvent updates for the GUI.
        """
        self.settings = settings
        self.llm = llm
        self.store = store
        self.progress = progress

    def worker_count(self, plan: dict) -> int:
        """Choose the worker pool size clamped to [min_coding_workers, max_coding_workers].

        Uses the maximum parallel wave width in the build plan's task DAG so wider
        first waves scale up to 3 workers while narrow plans still run at least 2.

        Args:
            plan: Parsed build_plan.json dictionary.

        Returns:
            Number of parallel worker coroutines to spawn (2 or 3 under defaults).
        """
        waves = task_waves(plan)
        max_width = max((len(wave) for wave in waves), default=0)
        return min(
            self.settings.max_coding_workers,
            max(self.settings.min_coding_workers, max_width),
        )

    def _emit(
        self,
        *,
        stage: str,
        agent: str,
        state: str,
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        """Emit a progress event safely through the shared events helper."""
        emit(
            self.progress,
            ProgressEvent(
                stage=stage,
                agent=agent,
                state=state,
                message=message,
                data=data or {},
            ),
        )

    async def run_tasks(self, plan: dict) -> dict[str, list[str]]:
        """Execute all tasks in the build plan DAG across parallel CodingAgent workers.

        Each worker opens its own MCP ArtifactClient inside its own asyncio task to
        satisfy AnyIO's same-task cancel-scope rule. Tasks are dynamically queued as
        soon as their dependencies finish.

        Args:
            plan: Validated build_plan.json dictionary.

        Returns:
            Mapping of task_id -> list of project-relative POSIX files written.

        Raises:
            StageError: With stage 'coding' if any worker fails due to LLM, MCP, or
                validation errors; sibling workers are cancelled and completed files
                and task_assignments.json are retained.
        """
        # Validate DAG structure up front before spawning MCP subprocesses.
        task_waves(plan)
        tasks = list(plan.get("tasks") or [])
        tasks_by_id: dict[str, dict] = {t["id"]: t for t in tasks}
        dependents: dict[str, list[str]] = {t["id"]: [] for t in tasks}
        in_degree: dict[str, int] = {t["id"]: 0 for t in tasks}

        for task in tasks:
            tid = task["id"]
            for dep in dict.fromkeys(task.get("depends_on") or []):
                in_degree[tid] += 1
                dependents[dep].append(tid)

        ready_queue: asyncio.Queue[dict | None] = asyncio.Queue()
        for task in tasks:
            if in_degree[task["id"]] == 0:
                ready_queue.put_nowait(task)

        n_workers = self.worker_count(plan)
        total_tasks = len(tasks)
        completed_count = 0
        results: dict[str, list[str]] = {}
        assignments: dict[str, dict[str, Any]] = {}
        failure_info: dict[str, Any] | None = None

        async def _worker(worker_name: str) -> None:
            nonlocal completed_count, failure_info
            # Open and close the MCP client strictly inside this worker's own task.
            async with ArtifactClient(
                run_dir=self.store.run_dir,
                role="coding",
                agent_name=worker_name,
                logger=self.store.logger,
                timeout_s=self.settings.mcp_timeout_s,
            ) as artifacts:
                agent = CodingAgent(
                    worker_name,
                    self.llm,
                    artifacts,
                    self.settings,
                    self.store.logger,
                    self.store.run_id,
                )
                while True:
                    self._emit(
                        stage="coding",
                        agent=worker_name,
                        state="progress",
                        message="Idle, waiting for ready task",
                        data={"status": "idle"},
                    )
                    task = await ready_queue.get()
                    if task is None:
                        break
                    tid = task["id"]
                    title = task.get("title", tid)
                    started_iso = datetime.now(timezone.utc).isoformat()
                    t0 = time.monotonic()
                    self._emit(
                        stage="coding",
                        agent=worker_name,
                        state="started",
                        message=f"Implementing {tid}: {title}",
                        data={"task_id": tid, "status": "working", "files": list(task.get("files") or [])},
                    )
                    try:
                        written = await agent.implement_task(plan, task)
                    except Exception as exc:
                        duration = round(time.monotonic() - t0, 3)
                        assignments[tid] = {
                            "worker": worker_name,
                            "status": "failed",
                            "started_at": started_iso,
                            "finished_at": datetime.now(timezone.utc).isoformat(),
                            "duration_s": duration,
                            "files": [],
                            "error": str(exc),
                        }
                        if failure_info is None:
                            failure_info = {"task_id": tid, "worker": worker_name, "error": exc}
                        self._emit(
                            stage="coding",
                            agent=worker_name,
                            state="failed",
                            message=f"Task {tid} failed: {exc}",
                            data={"task_id": tid, "status": "failed"},
                        )
                        raise

                    duration = round(time.monotonic() - t0, 3)
                    results[tid] = written
                    assignments[tid] = {
                        "worker": worker_name,
                        "status": "done",
                        "started_at": started_iso,
                        "finished_at": datetime.now(timezone.utc).isoformat(),
                        "duration_s": duration,
                        "files": written,
                    }
                    self._emit(
                        stage="coding",
                        agent=worker_name,
                        state="done",
                        message=f"Completed {tid}: {', '.join(written)}",
                        data={"task_id": tid, "status": "done", "files": written},
                    )

                    completed_count += 1
                    for child_id in dependents[tid]:
                        in_degree[child_id] -= 1
                        if in_degree[child_id] == 0:
                            ready_queue.put_nowait(tasks_by_id[child_id])
                    if completed_count == total_tasks:
                        for _ in range(n_workers):
                            ready_queue.put_nowait(None)

        worker_tasks = [
            asyncio.create_task(_worker(f"coding_agent_{idx}"), name=f"coding_agent_{idx}")
            for idx in range(1, n_workers + 1)
        ]

        try:
            done, pending = await asyncio.wait(
                worker_tasks,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            first_exc: BaseException | None = None
            for finished in done:
                exc = finished.exception()
                if exc is not None and first_exc is None:
                    first_exc = exc

            if first_exc is not None:
                for task_handle in pending:
                    task_handle.cancel()
                await asyncio.gather(*worker_tasks, return_exceptions=True)
            else:
                # All tasks in `done` succeeded; finish awaiting any remaining workers.
                while pending:
                    more_done, pending = await asyncio.wait(
                        pending,
                        return_when=asyncio.FIRST_EXCEPTION,
                    )
                    for finished in more_done:
                        exc = finished.exception()
                        if exc is not None and first_exc is None:
                            first_exc = exc
                    if first_exc is not None:
                        for task_handle in pending:
                            task_handle.cancel()
                        await asyncio.gather(*worker_tasks, return_exceptions=True)
                        break
        except BaseException:
            for task_handle in worker_tasks:
                if not task_handle.done():
                    task_handle.cancel()
            await asyncio.gather(*worker_tasks, return_exceptions=True)
            raise
        finally:
            self.store.write_json(
                "reports/task_assignments.json",
                {
                    "worker_count": n_workers,
                    "completed_tasks": sorted(results.keys()),
                    "tasks": assignments,
                },
            )

        if first_exc is not None:
            if failure_info is not None:
                tid = failure_info["task_id"]
                worker_name = failure_info["worker"]
                cause = failure_info["error"]
                completed_list = sorted(results.keys())
                msg = (
                    f"Coding failed on task {tid} on {worker_name}: {cause} "
                    f"(completed tasks: {completed_list})"
                )
                raise StageError("coding", msg, cause=cause) from cause
            raise StageError("coding", f"Coding worker pool failed: {first_exc}", cause=first_exc) from first_exc

        return results

    async def run_fixes(self, plan: dict, work_items: list[dict], stage: str) -> list[dict]:
        """Execute repair work items across parallel coding workers, merging file overlaps.

        Args:
            plan: Validated build_plan.json dictionary.
            work_items: List of fix work_item dicts (integration or APP_BUG reports).
            stage: Pipeline stage name for ProgressEvent and StageError reporting.

        Returns:
            List of result dicts: {work_item_id, worker, changed_files, disputes, notes}.

        Raises:
            StageError: With the provided stage name if any worker fails.
        """
        if not work_items:
            return []

        merged_items = _merge_overlapping_work_items(work_items)
        n_workers = min(self.worker_count(plan), len(merged_items))
        work_queue: asyncio.Queue[dict | None] = asyncio.Queue()
        for item in merged_items:
            work_queue.put_nowait(item)
        for _ in range(n_workers):
            work_queue.put_nowait(None)

        fix_results: list[dict] = []
        failure_info: dict[str, Any] | None = None

        async def _fix_worker(worker_name: str) -> None:
            nonlocal failure_info
            async with ArtifactClient(
                run_dir=self.store.run_dir,
                role="coding",
                agent_name=worker_name,
                logger=self.store.logger,
                timeout_s=self.settings.mcp_timeout_s,
            ) as artifacts:
                agent = CodingAgent(
                    worker_name,
                    self.llm,
                    artifacts,
                    self.settings,
                    self.store.logger,
                    self.store.run_id,
                )
                while True:
                    self._emit(
                        stage=stage,
                        agent=worker_name,
                        state="progress",
                        message="Idle, waiting for fix item",
                        data={"status": "idle"},
                    )
                    item = await work_queue.get()
                    if item is None:
                        break
                    item_id = str(item.get("id", "fix"))
                    self._emit(
                        stage=stage,
                        agent=worker_name,
                        state="started",
                        message=f"Fixing {item_id}",
                        data={"work_item_id": item_id, "status": "working", "files": list(item.get("files") or [])},
                    )
                    try:
                        outcome = await agent.fix(plan, item)
                    except Exception as exc:
                        if failure_info is None:
                            failure_info = {"work_item_id": item_id, "worker": worker_name, "error": exc}
                        self._emit(
                            stage=stage,
                            agent=worker_name,
                            state="failed",
                            message=f"Fix {item_id} failed: {exc}",
                            data={"work_item_id": item_id, "status": "failed"},
                        )
                        raise

                    entry = {
                        "work_item_id": item_id,
                        "worker": worker_name,
                        "changed_files": outcome["changed_files"],
                        "disputes": outcome["disputes"],
                        "notes": outcome["notes"],
                    }
                    fix_results.append(entry)
                    self._emit(
                        stage=stage,
                        agent=worker_name,
                        state="done",
                        message=f"Finished fix {item_id}",
                        data={
                            "work_item_id": item_id,
                            "status": "done",
                            "changed_files": outcome["changed_files"],
                            "disputes": len(outcome["disputes"]),
                        },
                    )

        worker_tasks = [
            asyncio.create_task(_fix_worker(f"coding_agent_{idx}"), name=f"coding_agent_{idx}")
            for idx in range(1, n_workers + 1)
        ]

        try:
            pending = set(worker_tasks)
            first_exc: BaseException | None = None
            while pending:
                done, pending = await asyncio.wait(
                    pending,
                    return_when=asyncio.FIRST_EXCEPTION,
                )
                for finished in done:
                    exc = finished.exception()
                    if exc is not None and first_exc is None:
                        first_exc = exc
                if first_exc is not None:
                    for task_handle in pending:
                        task_handle.cancel()
                    await asyncio.gather(*worker_tasks, return_exceptions=True)
                    break
        except BaseException:
            for task_handle in worker_tasks:
                if not task_handle.done():
                    task_handle.cancel()
            await asyncio.gather(*worker_tasks, return_exceptions=True)
            raise

        if first_exc is not None:
            if failure_info is not None:
                item_id = failure_info["work_item_id"]
                worker_name = failure_info["worker"]
                cause = failure_info["error"]
                raise StageError(
                    stage,
                    f"Fix failed on work item {item_id} on {worker_name}: {cause}",
                    cause=cause,
                ) from cause
            raise StageError(stage, f"Fix worker pool failed: {first_exc}", cause=first_exc) from first_exc

        return fix_results
