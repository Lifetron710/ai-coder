# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/config.py — Load run settings and prepare child process environments.
"""Configuration shared by the CLI, coordinator, agents, and runner."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

import dotenv

KEY_ENV_NAMES = (
    "GEMINI_API_KEY_STUDENT_1",
    "GEMINI_API_KEY_STUDENT_2",
    "GEMINI_API_KEY_STUDENT_3",
    "GEMINI_API_KEY_STUDENT_4",
)
_SECRET_MARKERS = ("GEMINI", "GOOGLE", "API_KEY", "TOKEN", "SECRET", "PASSWORD")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """Immutable run configuration. Exclude credential material from diagnostic reprs."""

    model_id: str
    api_keys: tuple[tuple[str, str], ...] = field(repr=False)
    repo_root: Path
    runs_dir: Path
    min_coding_workers: int = 2
    max_coding_workers: int = 3
    min_tests: int = 10
    target_tests: int = 12
    pass_threshold: float = 0.80
    max_test_retries: int = 3
    max_integration_fixes: int = 2
    llm_max_attempts: int = 4
    llm_timeout_s: float = 240.0
    max_output_tokens: int = 32768
    temperature: float = 0.2
    key_cooldown_s: float = 30.0
    example_timeout_s: int = 60
    pytest_timeout_s: int = 180
    mcp_timeout_s: float = 30.0
    max_brief_chars: int = 300_000


def _env_value(name: str) -> str:
    """Treat blanks and unedited example credentials as absent."""
    value = os.getenv(name, "").strip()
    return "" if value.upper().startswith(("<", "YOUR")) else value


def _numeric_overrides() -> dict[str, int | float]:
    """Use each numeric default's type and retain defaults for unusable overrides."""
    overrides = {}
    allow_zero = {"temperature", "key_cooldown_s", "max_test_retries", "max_integration_fixes",
                  "pass_threshold"}
    for setting in fields(Settings):
        default = setting.default
        name = "AI_CODER_" + setting.name.upper()
        raw = os.getenv(name)
        if raw is None or not isinstance(default, (int, float)):
            continue
        try:
            value = type(default)(raw)
            if (not math.isfinite(value) or value < 0
                    or (value == 0 and setting.name not in allow_zero)
                    or (setting.name == "pass_threshold" and value > 1)):
                raise ValueError
        except (ValueError, OverflowError):
            _LOGGER.warning("Ignoring invalid numeric setting %s", name)
        else:
            overrides[setting.name] = value
    return overrides


def load_settings(require_keys: bool = True) -> Settings:
    """Load repository .env defaults, giving existing process variables precedence."""
    repo_root = Path(__file__).resolve().parents[1]
    dotenv.load_dotenv(repo_root / ".env", override=False)
    keys = []
    for index, env_name in enumerate(KEY_ENV_NAMES, start=1):
        value = _env_value(env_name)
        if value:
            keys.append((f"student_{index}", value))
    if require_keys and not keys:
        names = ", ".join(KEY_ENV_NAMES)
        raise ValueError(f"No Gemini API keys configured. Set one or more of {names} in the environment or .env.")
    if keys and len(keys) < len(KEY_ENV_NAMES):
        _LOGGER.warning(
            "Only %d of %d student API keys configured; usage cannot be spread evenly.",
            len(keys),
            len(KEY_ENV_NAMES),
        )
    return Settings(
        model_id=_env_value("GEMINI_MODEL") or "gemini-4-hydrogen",
        api_keys=tuple(keys), repo_root=repo_root, runs_dir=repo_root / "runs",
        **_numeric_overrides(),
    )


def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Apply overrides before filtering so child processes cannot inherit model secrets."""
    merged = {**os.environ, **(extra or {})}
    env = {name: value for name, value in merged.items()
           if not any(marker in name.upper() for marker in _SECRET_MARKERS)}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
    return env
