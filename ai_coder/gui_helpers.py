# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/gui_helpers.py — Packaging, formatting, and artifact-loading helpers for app.py.
"""Pure helper functions backing the Streamlit GUI tabs, archive export, and live agent view."""

from __future__ import annotations

import io
import os
import re
import stat
import zipfile
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from ai_coder.events import ProgressEvent
from ai_coder.run_store import RunStore, safe_join
from ai_coder.runner import CommandResult
from ai_coder.usage import UsageTracker

_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
_CACHE_SUFFIXES = (".pyc", ".pyo")
_TRIAGE_FILE_RE = re.compile(r"^triage_attempt_(\d+)\.json$")

_LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".jsonl": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".xml": "xml",
    ".ini": "ini",
    ".cfg": "ini",
    ".sh": "bash",
    ".bash": "bash",
    ".ps1": "powershell",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
    ".txt": "text",
}

STATE_ICONS: dict[str, str] = {
    "pending": "⏸️",
    "started": "🔄",
    "progress": "⏳",
    "done": "✅",
    "failed": "❌",
}

_CANONICAL_AGENT_ORDER = (
    "orchestrator_agent",
    "coding_agent_1",
    "coding_agent_2",
    "coding_agent_3",
    "testing_agent",
    "runner",
    "coordinator",
)


def _is_safe_regular_file(path: Path) -> bool:
    """Return True when path is an ordinary file and not a symlink or reparse point."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISREG(info.st_mode)


def zip_project(project_dir: Path) -> bytes:
    """Create an in-memory ZIP archive of ``project_dir`` excluding Python/pytest caches.

    Files are written in deterministic sorted POSIX order relative to ``project_dir``
    so extracting the archive yields a ready-to-run Python project folder.

    Args:
        project_dir: Path to ``runs/<run-id>/project``.

    Returns:
        Raw bytes of the deflated ``.zip`` archive (empty archive if directory is absent).
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        if not project_dir.is_dir():
            return buffer.getvalue()

        rel_files: list[tuple[str, Path]] = []
        for root, dirs, files in os.walk(project_dir, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs if d not in _CACHE_DIRS and not d.startswith(".previous-")
            )
            for fname in files:
                if fname.endswith(_CACHE_SUFFIXES):
                    continue
                full_path = Path(root) / fname
                if not _is_safe_regular_file(full_path):
                    continue
                rel_posix = full_path.relative_to(project_dir).as_posix()
                rel_files.append((rel_posix, full_path))

        for rel_posix, full_path in sorted(rel_files, key=lambda item: item[0]):
            archive.write(full_path, arcname=rel_posix)

    return buffer.getvalue()


def file_language(path: str | Path) -> str:
    """Map a file path or filename to a ``st.code`` syntax-highlighting language name.

    Args:
        path: Relative or absolute file path.

    Returns:
        Streamlit-compatible language identifier string (defaults to ``"text"``).
    """
    p = Path(str(path))
    suffix = p.suffix.lower()
    if suffix in _LANGUAGE_BY_SUFFIX:
        return _LANGUAGE_BY_SUFFIX[suffix]
    if p.name.lower() in {"dockerfile", "makefile"}:
        return p.name.lower()
    return "text"


def format_command_result(result: CommandResult | Mapping[str, Any] | None) -> str:
    """Format a subprocess :class:`CommandResult` (or its JSON dict) for ``st.code``.

    Preserves command vector, exit status, wall-clock duration, timeout warning,
    stdout, and stderr in a single copyable diagnostic block.

    Args:
        result: :class:`CommandResult` dataclass, deserialized dict, or ``None``.

    Returns:
        Human-readable multi-line text summary.
    """
    if result is None:
        return "No command execution recorded."

    data: Mapping[str, Any]
    if isinstance(result, CommandResult) or is_dataclass(result):
        data = asdict(result)  # type: ignore[arg-type]
    elif isinstance(result, Mapping):
        data = result
    else:
        return str(result)

    raw_cmd = data.get("cmd") or []
    cmd_str = " ".join(str(part) for part in raw_cmd) if isinstance(raw_cmd, Sequence) and not isinstance(raw_cmd, str) else str(raw_cmd)
    exit_code = data.get("exit_code", "?")
    duration_raw = data.get("duration_s", 0.0)
    duration_str = f"{float(duration_raw):.2f}s" if isinstance(duration_raw, (int, float)) else str(duration_raw)
    timed_out = bool(data.get("timed_out", False))
    stdout = str(data.get("stdout") or "").rstrip()
    stderr = str(data.get("stderr") or "").rstrip()

    header = f"$ {cmd_str}\nExit code: {exit_code} | Duration: {duration_str}"
    if timed_out:
        header += " | [TIMED OUT]"

    parts = [header]
    if stdout:
        parts.append(f"\n--- stdout ---\n{stdout}")
    if stderr:
        parts.append(f"\n--- stderr ---\n{stderr}")
    if not stdout and not stderr:
        parts.append("\n(no stdout or stderr output)")
    return "\n".join(parts)


def _tail_lines(path: Path, max_lines: int = 200) -> list[str]:
    """Read up to the last ``max_lines`` UTF-8 lines from ``path`` without failing."""
    if max_lines <= 0 or not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            return [line.rstrip("\r\n") for line in deque(stream, maxlen=max_lines)]
    except OSError:
        return []


def _load_latest_triage(store: RunStore) -> dict[str, Any]:
    """Find and parse the highest-numbered ``reports/triage_attempt_<n>.json`` if present."""
    reports_dir = store.reports_dir
    if not reports_dir.is_dir():
        return {}
    best_attempt = -1
    best_name = ""
    try:
        for entry in reports_dir.iterdir():
            if not entry.is_file():
                continue
            match = _TRIAGE_FILE_RE.match(entry.name)
            if match:
                attempt_num = int(match.group(1))
                if attempt_num > best_attempt:
                    best_attempt = attempt_num
                    best_name = entry.name
    except OSError:
        return {}

    if not best_name:
        return {}
    loaded = store.read_json(f"reports/{best_name}", {})
    return loaded if isinstance(loaded, dict) else {}


def load_run_view(run_dir: Path, max_log_lines: int = 200) -> dict[str, Any]:
    """Load all display artifacts for a run directory tolerantly for the Results GUI.

    Missing, partial, or corrupted JSON files degrade to empty dicts/lists so the
    GUI can still display completed stages, source files, and model usage when a
    run stopped mid-pipeline.

    Args:
        run_dir: Path to ``runs/<run-id>``.
        max_log_lines: Maximum trailing lines to read from JSONL log files.

    Returns:
        Dictionary containing ``status``, ``plan``, ``files`` (plus ``source_files``
        and ``test_files``), ``usage`` (from :meth:`UsageTracker.load`),
        ``test_loop_summary``, ``task_assignments``, ``test_plan``, ``latest_triage``,
        ``execution_output``, ``log_lines``, and ``mcp_audit_lines``.
    """
    resolved_run = run_dir.resolve()
    store = RunStore(resolved_run.parent, resolved_run.name)

    def _dict_json(rel: str) -> dict[str, Any]:
        val = store.read_json(rel, {})
        return val if isinstance(val, dict) else {}

    def _opt_text(rel: str) -> str:
        try:
            return store.read_text(rel)
        except (OSError, ValueError, UnicodeError):
            return ""

    try:
        files = store.list_project_files() if store.project_dir.is_dir() else []
    except (OSError, ValueError):
        files = []

    source_files = [
        f for f in files if not (f == "tests" or f.casefold().startswith("tests/"))
    ]
    test_files = [
        f for f in files if f.casefold().startswith("tests/")
    ]

    manifest_raw = store.read_json("input_manifest.json", [])
    input_manifest = manifest_raw if isinstance(manifest_raw, list) else []

    try:
        log_lines = _tail_lines(safe_join(store.run_dir, "run_log.jsonl"), max_lines=max_log_lines)
    except ValueError:
        log_lines = []

    try:
        mcp_audit_lines = _tail_lines(safe_join(store.run_dir, "mcp_audit.jsonl"), max_lines=max_log_lines)
    except ValueError:
        mcp_audit_lines = []

    return {
        "run_id": store.run_id,
        "run_dir": store.run_dir,
        "project_dir": store.project_dir,
        "status": _dict_json("status.json"),
        "brief": _opt_text("brief.md"),
        "input_manifest": input_manifest,
        "plan": _dict_json("build_plan.json"),
        "plan_md": _opt_text("build_plan.md"),
        "files": files,
        "source_files": source_files,
        "test_files": test_files,
        "project_readme": _opt_text("project/README.md"),
        "usage": UsageTracker.load(store.run_dir),
        "test_loop_summary": _dict_json("reports/test_loop_summary.json"),
        "task_assignments": _dict_json("reports/task_assignments.json"),
        "test_plan": _dict_json("reports/test_plan.json"),
        "latest_triage": _load_latest_triage(store),
        "integration_check": _dict_json("reports/integration_check.json"),
        "execution_output": _dict_json("execution_output.json"),
        "execution_text": _opt_text("execution_output.txt"),
        "log_lines": log_lines,
        "mcp_audit_lines": mcp_audit_lines,
    }


def read_project_file_safe(run_dir: Path, project_rel_path: str) -> str:
    """Read one generated file under ``runs/<id>/project`` safely as UTF-8 text.

    Args:
        run_dir: Path to ``runs/<run-id>``.
        project_rel_path: Project-relative POSIX file path.

    Returns:
        File contents, or an explanatory placeholder if unreadable.
    """
    try:
        target = safe_join(run_dir, f"project/{project_rel_path}")
        return target.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError) as exc:
        return f"# Unable to read {project_rel_path}: {exc}"


def worker_table(events: Sequence[ProgressEvent | Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate a stream of :class:`ProgressEvent` updates into per-agent status rows.

    Only coding workers that were actually instantiated (via ``worker_count`` metadata
    or direct worker events) are included alongside ``orchestrator_agent``,
    ``testing_agent``, and ``runner``. Also reconciles ``Coordinator``'s final
    ``finalize`` completion event so ``runner`` transitions cleanly to ``done``.

    Args:
        events: Chronological sequence of :class:`ProgressEvent` objects or dicts.

    Returns:
        Ordered list of dicts with keys ``agent``, ``stage``, ``state``, ``icon``,
        ``detail``, and ``message``.
    """
    rows_by_agent: dict[str, dict[str, Any]] = {}

    for raw in events:
        if isinstance(raw, ProgressEvent):
            stage = raw.stage
            agent = raw.agent
            state = raw.state
            message = raw.message
            attempt = raw.attempt
            data = raw.data or {}
        elif isinstance(raw, Mapping):
            stage = str(raw.get("stage") or "")
            agent = str(raw.get("agent") or "")
            state = str(raw.get("state") or "")
            message = str(raw.get("message") or "")
            attempt = raw.get("attempt")
            data = raw.get("data") if isinstance(raw.get("data"), Mapping) else {}
        else:
            continue

        # Pre-populate the exact instantiated coding_agent_1..N slots when coding starts.
        if stage == "coding" and isinstance(data.get("worker_count"), int):
            for idx in range(1, data["worker_count"] + 1):
                wname = f"coding_agent_{idx}"
                rows_by_agent.setdefault(
                    wname,
                    {
                        "agent": wname,
                        "stage": "coding",
                        "state": "pending",
                        "icon": STATE_ICONS["pending"],
                        "detail": "",
                        "message": "Queued",
                    },
                )

        # Coordinator emits finalize completion under agent='coordinator'; reflect on runner too.
        if stage == "finalize" and state == "done" and "runner" in rows_by_agent:
            runner_row = rows_by_agent["runner"]
            if runner_row["state"] in {"started", "progress"}:
                runner_row["stage"] = "finalize"
                runner_row["state"] = "done"
                runner_row["icon"] = STATE_ICONS["done"]
                runner_row["message"] = message

        if not agent:
            continue

        detail_parts: list[str] = []
        if data.get("task_id"):
            detail_parts.append(f"task {data['task_id']}")
        elif data.get("work_item_id"):
            detail_parts.append(f"fix {data['work_item_id']}")
        if attempt is not None:
            detail_parts.append(f"attempt {attempt}")

        rows_by_agent[agent] = {
            "agent": agent,
            "stage": stage,
            "state": state,
            "icon": STATE_ICONS.get(state, "•"),
            "detail": ", ".join(detail_parts),
            "message": message,
        }

    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in _CANONICAL_AGENT_ORDER:
        if name in rows_by_agent:
            ordered.append(rows_by_agent[name])
            seen.add(name)
    for name, row in rows_by_agent.items():
        if name not in seen:
            ordered.append(row)
    return ordered


def build_task_breakdown_rows(
    plan: Mapping[str, Any],
    task_assignments: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Combine ``build_plan.json`` tasks with ``reports/task_assignments.json`` worker telemetry.

    Args:
        plan: Parsed ``build_plan.json`` mapping.
        task_assignments: Parsed ``reports/task_assignments.json`` mapping.

    Returns:
        List of flat table row dicts showing task ID, title, assigned worker, status,
        dependencies, and owned files.
    """
    assigned_map = task_assignments.get("tasks")
    assigned_by_id = assigned_map if isinstance(assigned_map, Mapping) else {}
    rows: list[dict[str, Any]] = []

    for task in plan.get("tasks") or []:
        if not isinstance(task, Mapping):
            continue
        tid = str(task.get("id") or "")
        info = assigned_by_id.get(tid)
        info_map = info if isinstance(info, Mapping) else {}
        deps = task.get("depends_on") or []
        files = task.get("files") or []
        rows.append({
            "Task": tid,
            "Title": str(task.get("title") or ""),
            "Assigned Worker": str(info_map.get("worker") or "—"),
            "Status": str(info_map.get("status") or "planned"),
            "Depends On": ", ".join(str(d) for d in deps) if isinstance(deps, list) and deps else "—",
            "Files": ", ".join(str(f) for f in files) if isinstance(files, list) else "",
        })
    return rows


def build_test_loop_rows(test_loop_summary: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build display rows for the test-fix loop history table and pass-rate chart.

    Args:
        test_loop_summary: Parsed ``reports/test_loop_summary.json`` mapping.

    Returns:
        List of row dicts with ``Attempt``, ``Collected``, ``Passed``, ``Pass %``,
        ``APP_BUG``, ``TEST_BUG``, and ``AMBIGUOUS`` columns.
    """
    history = test_loop_summary.get("history")
    if not isinstance(history, list):
        return []

    rows: list[dict[str, Any]] = []
    for entry in history:
        if not isinstance(entry, Mapping):
            continue
        attempt = entry.get("attempt", 0)
        collected = int(entry.get("collected", 0) or 0)
        passed = int(entry.get("passed", 0) or 0)
        raw_rate = entry.get("pass_rate", 0.0)
        pass_pct = round(float(raw_rate) * 100.0, 1) if isinstance(raw_rate, (int, float)) else 0.0
        triage = entry.get("triage_counts")
        triage_map = triage if isinstance(triage, Mapping) else {}
        rows.append({
            "Attempt": f"Attempt {attempt}",
            "Collected": collected,
            "Passed": passed,
            "Pass %": pass_pct,
            "APP_BUG": int(triage_map.get("APP_BUG", 0) or 0),
            "TEST_BUG": int(triage_map.get("TEST_BUG", 0) or 0),
            "AMBIGUOUS": int(triage_map.get("AMBIGUOUS", 0) or 0),
        })
    return rows
