# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/usage.py — Account for model requests and provider-reported tokens.
"""Per-run usage reports for the shared instrumented model client."""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path

from ai_coder.run_store import atomic_write_text, safe_join


@dataclass
class CallRecord:
    """Account for one dispatched request, preserving absent provider counts as None."""

    call_id: str
    timestamp: str
    agent: str
    model_id: str
    key_label: str
    attempt: int
    status: str
    prompt_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    error: str | None = None


class UsageTracker:
    """Aggregate all agents' dispatched attempts for a single run under one lock."""

    def __init__(self, run_dir: Path | None) -> None:
        """Start an empty ledger, optionally persisting after every dispatched attempt."""
        self._run_dir = run_dir
        self._lock = threading.Lock()
        self._models: dict[str, dict[str, int]] = {}
        self._agents: dict[str, dict[str, int]] = {}
        self._keys: dict[str, dict[str, int]] = {}
        self._partial: list[str] = []
        self._calls: list[dict] = []

    def record(self, rec: CallRecord) -> None:
        """Count one physical API attempt and save all three reports before returning."""
        # The provider's total takes precedence, even if zero. A component sum can
        # only use the counts actually supplied. Prompt length is never a token estimate.
        tokens = rec.total_tokens
        has_usage = any(count is not None for count in (tokens, rec.prompt_tokens, rec.output_tokens))
        if tokens is None:
            tokens = (rec.prompt_tokens or 0) + (rec.output_tokens or 0)

        details = asdict(rec)
        if rec.status == "ok" and not has_usage:
            details["status"] = "ok_no_usage"
        with self._lock:
            for totals, name in ((self._models, rec.model_id), (self._agents, rec.agent),
                                 (self._keys, rec.key_label)):
                bucket = totals.setdefault(name, {"numApiCalls": 0, "totalTokens": 0})
                # A retry, JSON repair, HTTP rejection or interrupted request was
                # still sent. Its call counts once in each dimension even with zero tokens.
                bucket["numApiCalls"] += 1
                bucket["totalTokens"] += tokens
            # A response without metadata or a dropped connection can hide billed
            # usage. A definitive HTTP rejection is counted without marking a gap.
            if details["status"] in {"ok_no_usage", "error_unknown_usage"}:
                self._partial.append(rec.call_id)
            self._calls.append(details)
            self._flush_locked()

    def usage_report(self) -> dict[str, dict[str, int]]:
        """Return a detached copy of the exact model totals required by the assignment."""
        with self._lock:
            return deepcopy(self._models)

    def by_key(self) -> dict[str, dict[str, int]]:
        """Return counts by key label so a run shows how usage was spread across student keys."""
        with self._lock:
            return deepcopy(self._keys)

    def by_agent(self) -> dict[str, dict[str, int]]:
        """Return the counts grouped by logical agent or parallel worker name."""
        with self._lock:
            return deepcopy(self._agents)

    def is_partial(self) -> bool:
        """Indicate whether any attempt may have incurred unreported token usage."""
        with self._lock:
            return bool(self._partial)

    def partial_call_ids(self) -> list[str]:
        """Return IDs that can be correlated with usage_partial events in the run log."""
        with self._lock:
            return list(self._partial)

    def _flush_locked(self) -> None:
        """Publish each complete JSON document while the caller owns the ledger lock."""
        if self._run_dir is None:
            return
        meta = {"partial": bool(self._partial), "partial_call_ids": self._partial,
                "by_agent": self._agents, "calls": self._calls}
        # Keep the complete accounting evidence even if publishing a summary fails.
        for filename, data in (("usage_meta.json", meta), ("usage.json", self._models),
                               ("key_usage.json", self._keys)):
            path = safe_join(self._run_dir, filename)
            atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def flush(self) -> None:
        """Persist the latest totals, including empty reports for runs with no requests."""
        with self._lock:
            self._flush_locked()

    @staticmethod
    def load(run_dir: Path) -> dict:
        """Read reports independently so a missing or corrupt file does not hide its peers."""
        result = {}
        for name, filename in (("usage", "usage.json"), ("meta", "usage_meta.json"),
                               ("keys", "key_usage.json")):
            try:
                data = json.loads(safe_join(run_dir, filename).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            result[name] = data if isinstance(data, dict) else {}
        return result
