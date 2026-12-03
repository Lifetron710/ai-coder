# Author: Nanfang Yang | Student ID: 14544976
"""Read saved run artifacts and prepare values for the Streamlit result panels."""

from __future__ import annotations

import io
import json
import os
from collections import deque
from collections.abc import Iterable, Mapping
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from ai_coder.events import ProgressEvent
from ai_coder.run_store import safe_join
from ai_coder.usage import UsageTracker

_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", ".git"}
_PRIVATE_NAMES = {".netrc", ".npmrc", ".pypirc", ".ssh", ".aws", "credentials.json", "secrets.toml"}
_PRIVATE_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
_LANGUAGES = {
    ".py": "python", ".json": "json", ".jsonl": "json", ".md": "markdown",
    ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".sh": "bash", ".csv": "csv",
}


def _private_project_entry(name: str) -> bool:
    """Keep local environment files and credential material out of the viewer and ZIP."""
    name = name.casefold()
    return (name.startswith(".env") or name in _PRIVATE_NAMES
            or Path(name).suffix in _PRIVATE_SUFFIXES)


def _project_files(project_dir: Path, errors: list[str]) -> dict[str, bytes]:
    """Read ordinary project files without following links or entering caches."""
    files = {}

    def record_walk_error(error: OSError) -> None:
        """Report a directory read error while allowing traversal to continue."""
        directory = Path(error.filename) if error.filename else project_dir
        errors.append(f"project/{directory.relative_to(project_dir).as_posix()}")

    try:
        safe_join(project_dir.parent, project_dir.name)
    except (OSError, ValueError):
        errors.append("project/")
        return files

    if not project_dir.exists():
        return files
    for directory, subdirs, names in os.walk(project_dir, onerror=record_walk_error):
        parent = Path(directory).relative_to(project_dir)
        for name in sorted(subdirs):
            relative = (parent / name).as_posix()
            if name in _CACHE_DIRS or _private_project_entry(name):
                subdirs.remove(name)
                continue
            try:
                safe_join(project_dir, relative)
            except (OSError, ValueError):
                subdirs.remove(name)
                errors.append(f"project/{relative}")
        for name in sorted(names):
            if name == ".DS_Store" or name.endswith((".pyc", ".pyo")) or _private_project_entry(name):
                continue
            relative = (parent / name).as_posix()
            try:
                files[relative] = safe_join(project_dir, relative).read_bytes()
            except (OSError, ValueError):
                errors.append(f"project/{relative}")
    return dict(sorted(files.items()))


def pack_project_files(files: Mapping[str, bytes]) -> bytes:
    """Package the already-filtered files of a saved run."""
    archive = io.BytesIO()
    with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return archive.getvalue()


def zip_project(project_dir: Path) -> bytes:
    """Return a cache-free ZIP of readable project files with project-relative names."""
    return pack_project_files(_project_files(project_dir, []))


def file_language(path: str | Path) -> str | None:
    """Choose syntax highlighting by extension, leaving unknown files as plain text."""
    return _LANGUAGES.get(Path(path).suffix.lower())


def format_command_result(result: object) -> str:
    """Combine saved or live command stdout and stderr for the output panel."""
    if isinstance(result, Mapping):
        parts = (result.get("stdout"), result.get("stderr"))
    else:
        parts = (getattr(result, "stdout", None), getattr(result, "stderr", None))
    return "\n".join(part.rstrip() for part in parts if isinstance(part, str) and part.strip())


def worker_table(events: Iterable[ProgressEvent]) -> list[dict]:
    """Return the latest status row for each coding worker seen in the event stream."""
    workers = {}
    for event in events:
        if event.agent.startswith("coding_agent_"):
            workers[event.agent] = {
                "worker": event.agent, "state": event.state, "attempt": event.attempt,
                "task": event.data.get("task_id") or event.data.get("work_item_id"),
                "message": event.message,
            }
    return list(workers.values())


def load_run_view(run_dir: Path) -> dict:
    """Load a read-only view, keeping valid artifacts when an optional file is absent or invalid."""
    errors = []

    def read_artifact(relative: str, *, kind: str = "json"):
        """Read one object, raw download, or the last 200 log lines."""
        fallback = {} if kind == "json" else None
        try:
            path = safe_join(run_dir, relative)
            if kind == "bytes":
                return path.read_bytes()
            if kind == "log":
                with path.open(encoding="utf-8", errors="replace") as stream:
                    return "".join(deque(stream, maxlen=200))
            text = path.read_text(encoding="utf-8")
            if kind == "text":
                return text
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data
        except FileNotFoundError:
            return fallback
        except (OSError, ValueError, RecursionError):
            errors.append(relative)
            return fallback

    try:
        reports = safe_join(run_dir, "reports")
        triage_paths = [path for path in reports.glob("triage_attempt_*.json")
                        if path.stem.rsplit("_", 1)[-1].isdigit()]
        latest = max(triage_paths, key=lambda path: int(path.stem.rsplit("_", 1)[-1]), default=None)
    except (OSError, ValueError):
        errors.append("reports/")
        latest = None

    try:
        usage = UsageTracker.load(run_dir)
    except RecursionError:
        usage = {key: read_artifact(name) for key, name in (
            ("usage", "usage.json"), ("meta", "usage_meta.json"), ("keys", "key_usage.json"),
        )}
    usage_file = read_artifact("usage.json", kind="bytes")
    if usage_file is not None:
        try:
            model_totals = json.loads(usage_file.decode("utf-8"))
            if not isinstance(model_totals, dict):
                raise ValueError("Expected a JSON object")
        except (ValueError, RecursionError):
            errors.append("usage.json")
            usage_file = None
        else:
            usage["usage"] = model_totals

    test_plan = read_artifact("reports/test_plan.json")
    test_plan.setdefault("tests", test_plan.get("test_plan", []))

    return {
        "status": read_artifact("status.json"),
        "plan": read_artifact("build_plan.json"),
        "files": _project_files(run_dir / "project", errors),
        "usage": usage,
        "usage_file": usage_file,
        "loop": read_artifact("reports/test_loop_summary.json"),
        "assignments": read_artifact("reports/task_assignments.json"),
        "test_plan": test_plan,
        "triage": read_artifact(f"reports/{latest.name}") if latest else {},
        "execution": read_artifact("execution_output.json"),
        "execution_text": read_artifact("execution_output.txt", kind="text"),
        "logs": {name: read_artifact(name, kind="log") for name in ("run_log.jsonl", "mcp_audit.jsonl")},
        "errors": errors,
    }
