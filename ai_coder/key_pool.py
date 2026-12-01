# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/key_pool.py — Rotate student Gemini keys round-robin for each request.
"""Round-robin key selection with monotonic cooldowns for parallel coding workers."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field


class NoKeyAvailableError(RuntimeError):
    """No key is configured or every configured key has been disabled."""


@dataclass(frozen=True)
class KeyLease:
    """One scheduled credential and the time its caller must wait before sending."""

    label: str
    key: str = field(repr=False)
    wait_s: float


@dataclass
class _KeyState:
    """Keep a credential's cooldown and permanent failure state under the pool lock."""

    key: str = field(repr=False)
    ready_at: float = float("-inf")
    penalty: float = 0.0
    disabled: bool = False


class KeyPool:
    """Rotate requests round-robin across student keys to spread quota usage evenly."""

    def __init__(
        self, keys: Sequence[tuple[str, str]], cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Preserve configuration order and initialize the round-robin cursor."""
        self._states = {label: _KeyState(key) for label, key in keys}
        self._order = list(self._states)
        self._cursor = 0
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = threading.Lock()

    def acquire(self) -> KeyLease:
        """Select the next ready key in strict round-robin order under the pool lock.

        Round-robin ensures consecutive requests—including concurrent requests from
        parallel coding workers—are distributed evenly across student_1..student_4
        quotas instead of exhausting a single student's key first.
        """
        with self._lock:
            n = len(self._order)
            if n == 0:
                raise NoKeyAvailableError("No configured Gemini key is available.")
            now = self._clock()
            soonest = None
            for offset in range(n):
                idx = (self._cursor + offset) % n
                label = self._order[idx]
                state = self._states[label]
                if state.disabled:
                    continue
                if state.ready_at <= now:
                    # Advance cursor past the selected key so the next request rotates.
                    self._cursor = (idx + 1) % n
                    return KeyLease(label, state.key, 0.0)
                wait = state.ready_at - now
                if soonest is None or wait < soonest.wait_s:
                    soonest = KeyLease(label, state.key, wait)
            if soonest is None:
                raise NoKeyAvailableError("No configured Gemini key is available.")
            return soonest

    def mark_rate_limited(self, label: str) -> None:
        """Double consecutive cooldowns up to 300 seconds using a monotonic deadline."""
        with self._lock:
            state = self._states[label]
            state.penalty = min(300.0, state.penalty * 2 or self._cooldown_s)
            state.ready_at = self._clock() + state.penalty

    def mark_success(self, label: str) -> None:
        """Reset a key's consecutive-429 penalty without reviving an invalid key."""
        with self._lock:
            state = self._states[label]
            state.penalty = 0.0
            state.ready_at = float("-inf")

    def mark_invalid(self, label: str) -> None:
        """Disable this credential for the lifetime of the pool."""
        with self._lock:
            self._states[label].disabled = True

    def labels(self) -> list[str]:
        """Return configured labels in priority order without exposing credentials."""
        return list(self._states)

    def status(self) -> dict[str, str]:
        """Read all scheduler states at a single instant for reporting."""
        with self._lock:
            now = self._clock()
            return {label: ("disabled" if state.disabled else
                            "cooling" if state.ready_at > now else "ready")
                    for label, state in self._states.items()}
