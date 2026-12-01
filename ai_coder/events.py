# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/events.py — Communicate stage progress and failures.
"""Progress notifications and stage errors shared with the coordinator and GUI."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class ProgressEvent:
    """Carry progress for one stage and agent, with a separate payload for each event."""

    stage: str
    agent: str
    state: str
    message: str = ""
    attempt: int | None = None
    data: dict = field(default_factory=dict)


ProgressCallback = Callable[[ProgressEvent], None]


class StageError(RuntimeError):
    """Identify the stage where generation stopped and retain its underlying cause."""

    def __init__(self, stage: str, message: str, cause: BaseException | None = None) -> None:
        """Keep presentation text separate from the exception used for diagnostics."""
        super().__init__(message)
        self.stage = stage
        self.message = message
        self.cause = cause


def emit(cb: ProgressCallback | None, event: ProgressEvent) -> None:
    """Isolate a failed progress listener so the coordinator can finish its work."""
    if cb is not None:
        try:
            cb(event)
        except Exception:
            logging.getLogger(__name__).warning("Progress callback failed for stage %s", event.stage)
