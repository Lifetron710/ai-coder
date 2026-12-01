# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_key_pool.py — Verify key scheduling and configuration without credentials.
"""Exercise the shared scheduler, environment boundary, and progress events offline."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ai_coder import config
from ai_coder.events import ProgressEvent, StageError, emit
from ai_coder.key_pool import KeyPool, NoKeyAvailableError


KEYS = [
    ("student_1", "dummy-key-1"),
    ("student_2", "dummy-key-2"),
    ("student_3", "dummy-key-3"),
    ("student_4", "dummy-key-4"),
]


def test_round_robin_order_and_parallel_spread() -> None:
    """Sequential and parallel requests rotate strictly across student_1..student_4."""
    pool = KeyPool(KEYS)
    sequential = [pool.acquire().label for _ in range(8)]
    assert sequential == [
        "student_1", "student_2", "student_3", "student_4",
        "student_1", "student_2", "student_3", "student_4",
    ]
    with ThreadPoolExecutor(max_workers=8) as workers:
        leases = list(workers.map(lambda _: pool.acquire(), range(80)))
    counts = Counter(lease.label for lease in leases)
    assert counts == {f"student_{i}": 20 for i in range(1, 5)}
    assert all(lease.wait_s == 0 and lease.key not in repr(lease) for lease in leases)


def test_cooling_and_permanently_disabled_keys() -> None:
    """Skip cooling keys, return soonest wait when all cool, and keep invalid keys disabled."""
    now = 100.0
    pool = KeyPool(KEYS[:2], cooldown_s=10, clock=lambda: now)
    pool.mark_rate_limited("student_1")
    assert pool.acquire().label == "student_2"
    now += 3
    pool.mark_rate_limited("student_2")
    lease = pool.acquire()
    assert (lease.label, lease.wait_s) == ("student_1", 7)
    now += 7
    assert pool.status() == {"student_1": "ready", "student_2": "cooling"}
    now += 3
    assert pool.acquire().label == "student_1"
    pool.mark_invalid("student_1")
    pool.mark_success("student_1")
    assert pool.acquire().label == "student_2"
    pool.mark_invalid("student_2")
    assert pool.labels() == ["student_1", "student_2"]
    with pytest.raises(NoKeyAvailableError):
        pool.acquire()


def test_backoff_cap_and_success_reset() -> None:
    """Success resets the consecutive-429 penalty, and repeated 429s cap at five minutes."""
    now = 0.0
    pool = KeyPool(KEYS[:1], cooldown_s=100, clock=lambda: now)
    for expected in [100, 200, 300, 300]:
        pool.mark_rate_limited("student_1")
        assert pool.acquire().wait_s == expected
        now += expected
    pool.mark_success("student_1")
    pool.mark_rate_limited("student_1")
    assert pool.acquire().wait_s == 100
    with pytest.raises(NoKeyAvailableError):
        KeyPool([]).acquire()


def test_settings_precedence_placeholders_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Real env wins over .env, placeholders are skipped, and <4 keys logs a warning."""
    monkeypatch.setattr(config, "__file__", str(tmp_path / "ai_coder" / "config.py"))
    for name in config.KEY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY_STUDENT_1=local-test-1\nGEMINI_MODEL=dotenv-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_2", " your_key_here ")
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_3", "<STUDENT_3_GEMINI_API_KEY>")
    monkeypatch.setenv("GEMINI_MODEL", "team-model")
    monkeypatch.setenv("AI_CODER_MAX_TEST_RETRIES", "0")
    monkeypatch.setenv("AI_CODER_MCP_TIMEOUT_S", "sensitive-invalid-value")
    with caplog.at_level("WARNING"):
        settings = config.load_settings()
    assert settings.api_keys == (("student_1", "local-test-1"),)
    assert settings.repo_root == tmp_path and settings.runs_dir == tmp_path / "runs"
    assert (settings.model_id, settings.max_test_retries, settings.mcp_timeout_s) == (
        "team-model", 0, 30.0
    )
    assert "AI_CODER_MCP_TIMEOUT_S" in caplog.text
    assert "sensitive-invalid-value" not in caplog.text
    assert "local-test-1" not in repr(settings) + caplog.text
    assert "student API keys configured" in caplog.text

    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_1", "override-test-1")
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_2", "local-test-2")
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_3", "local-test-3")
    monkeypatch.setenv("GEMINI_API_KEY_STUDENT_4", "local-test-4")
    caplog.clear()
    with caplog.at_level("WARNING"):
        full = config.load_settings()
    assert full.api_keys == (
        ("student_1", "override-test-1"),
        ("student_2", "local-test-2"),
        ("student_3", "local-test-3"),
        ("student_4", "local-test-4"),
    )
    assert "student API keys configured" not in caplog.text

    for name in config.KEY_ENV_NAMES:
        monkeypatch.setenv(name, "")
    assert config.load_settings(require_keys=False).api_keys == ()
    with pytest.raises(ValueError) as error:
        config.load_settings()
    assert all(name in str(error.value) for name in config.KEY_ENV_NAMES)


def test_child_environment_scrubs_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scrub the merged environment so an extra variable cannot reintroduce a secret."""
    sensitive = [*config.KEY_ENV_NAMES, "gEmInI_model", "GOOGLE_creds",
                 "a_api_key_b", "token", "secret", "password"]
    for name in sensitive:
        monkeypatch.setenv(name, "dummy")
    child = config.scrubbed_env({"extra_TOKEN": "dummy", "NORMAL_TEST_VAR": "keep"})
    assert all(name.upper() not in {k.upper() for k in child} for name in sensitive)
    assert "extra_TOKEN" not in child and child["NORMAL_TEST_VAR"] == "keep"
    assert child["PYTHONDONTWRITEBYTECODE"] == "1" and child["PYTHONHASHSEED"] == "0"


def test_progress_callback_isolation(caplog: pytest.LogCaptureFixture) -> None:
    """A failed listener leaves progress reporting and the stage error contract usable."""
    event = ProgressEvent("testing", "testing_agent", "started")
    received = []
    emit(received.append, event)
    emit(None, event)

    def failing_callback(_: ProgressEvent) -> None:
        """Model a failing GUI callback without involving a GUI."""
        raise RuntimeError("dummy callback error")

    emit(failing_callback, event)
    assert received == [event] and caplog.records
    cause = RuntimeError("model failure")
    failure = StageError("testing", "Tests unavailable", cause)
    assert (failure.stage, failure.message, failure.cause) == ("testing", "Tests unavailable", cause)


@pytest.mark.parametrize("first_ok", [True, False])
def test_setup_ping_visits_each_label_once_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], first_ok: bool
) -> None:
    """A failed key cannot hide behind a retry or prevent checks of subsequent keys."""
    import asyncio
    from ai_coder.llm_client import GeminiTransport, TransportError
    from scripts.check_setup import _ping
    from tests.fakes import FakeTransport

    fake = FakeTransport(
        ["OK" if first_ok else TransportError("key rejected", 403, False, False, True, False), "OK", "OK", "OK"],
        usage=(1, 1, 2), key_labels={key: label for label, key in KEYS},
    )
    monkeypatch.setattr(GeminiTransport, "send", fake.send)
    settings = config.Settings("fake-model", tuple(KEYS), tmp_path, tmp_path)
    assert asyncio.run(_ping(settings)) is first_ok
    assert fake.key_labels == [label for label, _ in KEYS]
    output = capsys.readouterr().out
    assert ("student_1: OK" if first_ok else "student_1: failed") in output
    assert "student_2: OK" in output and "student_4: OK" in output
    assert '"numApiCalls": 4' in output
    assert f'"totalTokens": {8 if first_ok else 6}' in output
    assert all(key not in output for _, key in KEYS)
