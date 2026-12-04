# Author: Tony Yuxiang Pan | Student ID: 11233108
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/run_store.py — Manage run artifacts, logs and project snapshots.
"""Filesystem storage shared by the coordinator and its MCP servers."""

from __future__ import annotations

import errno
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO


_CACHE_DIRS = {"__pycache__", ".pytest_cache"}
_DEVICE_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.I)


def new_run_id() -> str:
    """Combine local wall time with a random suffix for simultaneous submissions."""
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def validate_relative_path(rel: str) -> None:
    """Require unambiguous POSIX segments that also name ordinary Windows files.

    Raises:
        ValueError: If the path can escape, alias a different name, or address a
            Windows device or alternate data stream.
    """
    if not isinstance(rel, str) or any(c in '<>:"|?*\\' or ord(c) < 32 for c in rel):
        raise ValueError("Expected a run-relative POSIX path")
    for part in rel.split("/"):
        device_stem = part.partition(".")[0].rstrip(" ")
        if not part or part.endswith((".", " ")) or _DEVICE_NAME.fullmatch(device_stem):
            raise ValueError("Invalid or ambiguous artifact path component")


def _check_entry(path: Path) -> None:
    """Reject links, junctions and special files before opening an artifact."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Artifact paths cannot contain reparse points")
    if not stat.S_ISDIR(info.st_mode) and not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        raise ValueError("Artifact paths must contain ordinary directories and files")


def safe_join(base: Path, rel: str) -> Path:
    """Resolve a portable path beneath base, rejecting links even within a run."""
    validate_relative_path(rel)
    _check_entry(base)
    root = base.resolve()
    candidate = root
    for part in rel.split("/"):
        candidate = candidate / part
        _check_entry(candidate)
    resolved = candidate.resolve()
    # Every path component is already checked for links and reparse points above;
    # on Windows, Path.resolve() can normalize casing/short names across concurrent writes.
    if not resolved.is_relative_to(root) or (os.name != "nt" and resolved != candidate):
        raise ValueError("Artifact path aliases another location")
    return resolved


def atomic_write_text(path: Path, content: str) -> None:
    """Publish complete UTF-8 text by replacing a flushed sibling on the same volume."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=path.parent, prefix=".write-", delete=False
    )
    try:
        with temp:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


@contextmanager
def _locked_log(path: Path) -> Iterator[BinaryIO]:
    """Lock a shared log across threads and processes, including Windows MCP children."""
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            # Place the lock beyond typical EOF so ordinary readers can still tail events.
            offset = 2**31 - 1
            stream.seek(offset)
            # The CRT's blocking lock sleeps a full second per collision. Poll a
            # nonblocking lock so adjacent agent events do not stall the pipeline.
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    time.sleep(0.01)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            stream.seek(0, os.SEEK_END)
            yield stream
        finally:
            if os.name == "nt":
                stream.seek(offset)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def append_json_line(path: Path, entry: dict[str, Any]) -> None:
    """Append one complete UTF-8 event while holding the log's interprocess lock."""
    line = (json.dumps(entry) + "\n").encode("utf-8")
    with _locked_log(path) as stream:
        stream.write(line)
        stream.flush()


class RunLogger:
    """Append timestamped coordinator and agent events to a run's JSONL file."""

    def __init__(self, run_dir: Path) -> None:
        """Keep the run root so each append checks the current log destination."""
        self._run_dir = run_dir

    def log(self, event: str, **fields: Any) -> None:
        """Record a UTC timestamp and the supplied structured event fields."""
        entry = {**fields, "ts": datetime.now(timezone.utc).isoformat(), "event": event}
        append_json_line(safe_join(self._run_dir, "run_log.jsonl"), entry)


def _single_name(value: str) -> str:
    """Validate run IDs and snapshot labels before using one as a directory name."""
    validate_relative_path(value)
    if "/" in value or value.startswith("."):
        raise ValueError("Expected one visible directory name")
    return value


def _ignore_snapshot_entries(directory: str, names: list[str]) -> set[str]:
    """Skip interpreter caches and refuse to follow links or copy special files."""
    ignored = _CACHE_DIRS.intersection(names)
    for name in set(names) - ignored:
        validate_relative_path(name)
        _check_entry(Path(directory) / name)
    return ignored


def _recover_tree(target: Path) -> Path:
    """Recover the previous tree after an interruption between the two renames."""
    backup = safe_join(target.parent, ".previous-" + target.name)
    if backup.exists():
        if not backup.is_dir():
            raise ValueError("Expected a directory for a saved tree")
        if target.exists():
            shutil.rmtree(backup)
        else:
            os.replace(backup, target)
    return backup


def _replace_tree(source: Path, target: Path) -> None:
    """Stage a full copy before swapping, keeping the previous tree until commit."""
    if target.exists() and not target.is_dir():
        raise ValueError("Expected a directory for the tree being replaced")
    backup = _recover_tree(target)
    with tempfile.TemporaryDirectory(prefix=".copy-", dir=target.parent) as staging:
        staged = Path(staging) / "tree"
        shutil.copytree(source, staged, ignore=_ignore_snapshot_entries)
        if target.exists():
            os.replace(target, backup)
        try:
            os.replace(staged, target)
        except OSError:
            if backup.exists():
                os.replace(backup, target)
            raise
        if backup.exists():
            shutil.rmtree(backup)


class RunStore:
    """Own one run's artifacts, status and recoverable app-plus-tests snapshots."""

    def __init__(self, runs_dir: Path, run_id: str) -> None:
        """Bind paths without creating a run or modifying an existing directory."""
        self.run_id = _single_name(run_id)
        self.run_dir = safe_join(runs_dir, self.run_id)
        self.project_dir = safe_join(self.run_dir, "project")
        self.reports_dir = safe_join(self.run_dir, "reports")
        self.snapshots_dir = safe_join(self.run_dir, "snapshots")
        self.logger = RunLogger(self.run_dir)

    @classmethod
    def create(cls, runs_dir: Path, brief: str, input_manifest: list[dict]) -> RunStore:
        """Reserve a fresh run directory, then persist inputs and the initial status."""
        runs_dir.mkdir(parents=True, exist_ok=True)
        while True:
            store = cls(runs_dir, new_run_id())
            try:
                store.run_dir.mkdir()
                break
            except FileExistsError:
                continue
        for directory in (store.project_dir, store.reports_dir, store.snapshots_dir):
            directory.mkdir()
        store.write_text("brief.md", brief)
        store.write_json("input_manifest.json", input_manifest)
        store.set_status(state="running", stage="created")
        store.logger.log("run_created", run_id=store.run_id)
        return store

    @classmethod
    def open(cls, runs_dir: Path, run_id: str) -> RunStore:
        """Open a saved run, recovering its previous project after an interrupted swap."""
        store = cls(runs_dir, run_id)
        if not store.run_dir.is_dir():
            raise FileNotFoundError(f"Run not found: {run_id}")
        if safe_join(store.run_dir, ".previous-project").exists():
            with _locked_log(safe_join(store.run_dir, "run_log.jsonl")):
                _recover_tree(store.project_dir)
        return store

    def write_text(self, rel: str, content: str) -> Path:
        """Write a confined UTF-8 artifact and return its absolute destination."""
        path = safe_join(self.run_dir, rel)
        atomic_write_text(path, content)
        return path

    def read_text(self, rel: str) -> str:
        """Read the UTF-8 artifact without translating its original line endings."""
        with safe_join(self.run_dir, rel).open(encoding="utf-8", newline="") as stream:
            return stream.read()

    def write_json(self, rel: str, obj: Any) -> Path:
        """Publish human-readable JSON with native Unicode through the text writer."""
        return self.write_text(rel, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")

    def read_json(self, rel: str, default: Any = None) -> Any:
        """Return the fallback for absent or malformed JSON, preserving path errors."""
        try:
            return json.loads(self.read_text(rel))
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            return default

    def exists(self, rel: str) -> bool:
        """Report whether a validated run-relative artifact or directory exists."""
        return safe_join(self.run_dir, rel).exists()

    def set_status(self, *, state: str, stage: str, message: str = "", **extra: Any) -> None:
        """Update status atomically and preserve the original submission time."""
        previous = self.read_json("status.json", {})
        now = datetime.now(timezone.utc).isoformat()
        created = previous.get("created", now) if isinstance(previous, dict) else now
        self.write_json("status.json", {
            **extra, "run_id": self.run_id, "created": created, "updated": now,
            "state": state, "stage": stage, "message": message,
        })

    def snapshot_project(self, label: str) -> Path:
        """Save a cache-free copy of the project and tests under a single label."""
        target = safe_join(self.run_dir, "snapshots/" + _single_name(label))
        with _locked_log(safe_join(self.run_dir, "run_log.jsonl")):
            _replace_tree(safe_join(self.run_dir, "project"), target)
        return target

    def restore_snapshot(self, label: str) -> None:
        """Restore the application and its tests from the same saved attempt."""
        source = safe_join(self.run_dir, "snapshots/" + _single_name(label))
        with _locked_log(safe_join(self.run_dir, "run_log.jsonl")):
            _recover_tree(source)
            _replace_tree(source, safe_join(self.run_dir, "project"))

    def list_project_files(self) -> list[str]:
        """List ordinary project files in portable order, pruning cache directories."""
        project = safe_join(self.run_dir, "project")
        result = []
        for directory, dirs, files in os.walk(project):
            dirs[:] = [name for name in dirs if name not in _CACHE_DIRS]
            for name in (*dirs, *files):
                validate_relative_path(name)
                _check_entry(Path(directory) / name)
            result.extend((Path(directory) / name).relative_to(project).as_posix() for name in files)
        return sorted(result)

    @staticmethod
    def list_runs(runs_dir: Path) -> list[dict]:
        """List runs newest first, keeping incomplete runs visible for inspection."""
        result = []
        if not runs_dir.is_dir():
            return result
        for child in runs_dir.iterdir():
            try:
                if child.name.startswith(".") or not child.is_dir():
                    continue
                store = RunStore(runs_dir, child.name)
                status = store.read_json("status.json", {})
                plan = store.read_json("build_plan.json", {})
                status = status if isinstance(status, dict) else {}
                plan = plan if isinstance(plan, dict) else {}
                result.append({
                    "run_id": child.name, "created": status.get("created", ""),
                    "state": status.get("state", "unknown"), "stage": status.get("stage", ""),
                    "project_name": plan.get("project_name", ""),
                })
            except (OSError, ValueError):
                continue
        return sorted(result, key=lambda run: (str(run["created"]), run["run_id"]), reverse=True)
