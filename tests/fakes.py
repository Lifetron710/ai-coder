# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/fakes.py — Scripted model responses for offline agent tests.
"""Deterministic transport shared by unit tests and the offline demo."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence

from ai_coder.llm_client import RawResponse, TransportError

Reply = str | RawResponse | TransportError


class FakeTransport:
    """Serve queued replies or route callbacks by system instruction and prompt."""

    def __init__(
        self,
        script: Sequence[Reply] | Callable[[str, str], Reply],
        *,
        usage: tuple[int | None, int | None, int | None] | None = (3, 2, 5),
        key_labels: Mapping[str, str] | None = None,
    ) -> None:
        """Use explicit fixture counts and an optional fake-key-to-label mapping.

        With no mapping, new fake keys receive labels in first-use order.
        A RawResponse in the script overrides the default usage for one call.
        """
        self._script = script if callable(script) else deque(script)
        self._usage = usage if usage is not None else (None, None, None)
        self._labels = dict(key_labels or {})
        self.key_labels: list[str] = []

    async def send(
        self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
        json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float,
    ) -> RawResponse:
        """Simulate one provider request, recording only its label in the history."""
        label = self._labels.setdefault(api_key, "primary" if not self._labels else "backup")
        self.key_labels.append(label)
        if callable(self._script):
            reply = self._script(system_instruction, prompt)
        else:
            reply = self._script.popleft()
        if isinstance(reply, TransportError):
            raise reply
        if isinstance(reply, RawResponse):
            return reply
        return RawResponse(reply, *self._usage)
