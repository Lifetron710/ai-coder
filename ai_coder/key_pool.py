# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/key_pool.py — Select a personal DeepSeek key for each request.
"""Primary-first key selection with monotonic cooldowns for parallel coding workers."""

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
    """Use the first ready key in configuration order, with the backup last."""

    def __init__(
        self, keys: Sequence[tuple[str, str]], cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Preserve configuration order and allow deterministic cooldown tests."""
        self._states = {label: _KeyState(key) for label, key in keys}
        self._cooldown_s = cooldown_s
        self._clock = clock
        self._lock = threading.Lock()

    def acquire(self) -> KeyLease:
        """Prefer the primary when ready. If both are cooling, wait for the first to recover."""
        with self._lock:
            now = self._clock()
            soonest = None
            for label, state in self._states.items():
                if state.disabled:
                    continue
                if state.ready_at <= now:
                    return KeyLease(label, state.key, 0.0)
                wait = state.ready_at - now
                if soonest is None or wait < soonest.wait_s:
                    soonest = KeyLease(label, state.key, wait)
            if soonest is None:
                raise NoKeyAvailableError("No configured DeepSeek key is available.")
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
