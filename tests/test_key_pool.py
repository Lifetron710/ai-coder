# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_key_pool.py — Verify key scheduling and configuration without credentials.
"""Exercise the shared scheduler, environment boundary, and progress events offline."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ai_coder import config
from ai_coder.events import ProgressEvent, StageError, emit
from ai_coder.key_pool import KeyPool, NoKeyAvailableError


KEYS = [("primary", "dummy-main-value"), ("backup", "dummy-spare-value")]


def test_default_model_is_flash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Load the default without reading the developer's local model override."""
    monkeypatch.setattr(config, "__file__", str(tmp_path / "ai_coder" / "config.py"))
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_MODEL", "old-model")
    monkeypatch.setenv("GEMINI_API_KEY", "old-key")
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_BACKUP"):
        monkeypatch.delenv(name, raising=False)
    settings = config.load_settings(require_keys=False)
    assert settings.model_id == "deepseek-flash"
    assert settings.api_keys == ()


def test_primary_preferred_under_parallel_load() -> None:
    """Parallel workers use the healthy primary without spending the backup's quota."""
    pool = KeyPool(KEYS)
    with ThreadPoolExecutor(max_workers=8) as workers:
        leases = list(workers.map(lambda _: pool.acquire(), range(80)))
    assert all(lease.label == "primary" for lease in leases)
    assert all(lease.wait_s == 0 and lease.key not in repr(lease) for lease in leases)


def test_cooling_and_permanently_disabled_keys() -> None:
    """Use the backup during primary cooldown and return to the primary when it recovers."""
    now = 100.0
    pool = KeyPool(KEYS, cooldown_s=10, clock=lambda: now)
    pool.mark_rate_limited("primary")
    assert pool.acquire().label == "backup"
    now += 3
    pool.mark_rate_limited("backup")
    lease = pool.acquire()
    assert (lease.label, lease.wait_s) == ("primary", 7)
    now += 7
    assert pool.status() == {"primary": "ready", "backup": "cooling"}
    now += 3
    assert pool.acquire().label == "primary"
    pool.mark_invalid("primary")
    pool.mark_success("primary")
    assert pool.acquire().label == "backup"
    pool.mark_invalid("backup")
    assert pool.labels() == ["primary", "backup"]
    with pytest.raises(NoKeyAvailableError):
        pool.acquire()


def test_backoff_cap_and_success_reset() -> None:
    """Success resets the consecutive-429 penalty, and repeated 429s cap at five minutes."""
    now = 0.0
    pool = KeyPool(KEYS[:1], cooldown_s=100, clock=lambda: now)
    for expected in [100, 200, 300, 300]:
        pool.mark_rate_limited("primary")
        assert pool.acquire().wait_s == expected
        now += expected
    pool.mark_success("primary")
    pool.mark_rate_limited("primary")
    assert pool.acquire().wait_s == 100
    with pytest.raises(NoKeyAvailableError):
        KeyPool([]).acquire()


def test_settings_precedence_placeholders_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Real env wins over .env, placeholders are skipped, and warnings omit raw values."""
    monkeypatch.setattr(config, "__file__", str(tmp_path / "ai_coder" / "config.py"))
    for name in config.KEY_ENV_NAMES:
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "DEEPSEEK_API_KEY=local-test-value\nDEEPSEEK_MODEL=dotenv-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY_BACKUP", " your_key_here ")
    monkeypatch.setenv("DEEPSEEK_MODEL", "team-model")
    monkeypatch.setenv("AI_CODER_MAX_TEST_RETRIES", "0")
    monkeypatch.setenv("AI_CODER_MCP_TIMEOUT_S", "sensitive-invalid-value")
    settings = config.load_settings()
    assert settings.api_keys == (("primary", "local-test-value"),)
    assert settings.repo_root == tmp_path and settings.runs_dir == tmp_path / "runs"
    assert (settings.model_id, settings.max_test_retries, settings.mcp_timeout_s) == (
        "team-model", 0, 30.0
    )
    assert "AI_CODER_MCP_TIMEOUT_S" in caplog.text
    assert "sensitive-invalid-value" not in caplog.text
    assert "local-test-value" not in repr(settings) + caplog.text
    monkeypatch.setenv("DEEPSEEK_API_KEY_BACKUP", "local-test-value")
    assert config.load_settings().api_keys == (("primary", "local-test-value"),)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "other-test-value")
    assert config.load_settings().api_keys == (("primary", "other-test-value"), ("backup", "local-test-value"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "<placeholder>")
    assert config.load_settings().api_keys == (("backup", "local-test-value"),)
    monkeypatch.setenv("DEEPSEEK_API_KEY_BACKUP", "")
    assert config.load_settings(require_keys=False).api_keys == ()
    with pytest.raises(ValueError) as error:
        config.load_settings()
    assert all(name in str(error.value) for name in config.KEY_ENV_NAMES)


def test_child_environment_scrubs_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scrub the merged environment so an extra variable cannot reintroduce a secret."""
    sensitive = ["DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_BACKUP", "dEePsEeK_model", "gEmInI_model", "GOOGLE_creds",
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


@pytest.mark.parametrize("primary_ok", [True, False])
def test_setup_ping_visits_each_label_once_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], primary_ok: bool
) -> None:
    """A failed key cannot hide behind a retry or prevent checks of subsequent keys."""
    import asyncio
    from ai_coder.llm_client import DeepSeekTransport, TransportError
    from scripts.check_setup import _ping
    from tests.fakes import FakeTransport

    fake = FakeTransport(
        ["OK" if primary_ok else TransportError("key rejected", 403, False, False, True, False), "OK"],
        usage=(1, 1, 2), key_labels={key: label for label, key in KEYS},
    )
    monkeypatch.setattr(DeepSeekTransport, "send", fake.send)
    settings = config.Settings("fake-model", tuple(KEYS), tmp_path, tmp_path)
    assert asyncio.run(_ping(settings)) is primary_ok
    assert fake.key_labels == [label for label, _ in KEYS]
    output = capsys.readouterr().out
    assert ("primary: OK" if primary_ok else "primary: failed") in output and "backup: OK" in output
    assert '"numApiCalls": 2' in output
    assert f'"totalTokens": {4 if primary_ok else 2}' in output
    assert all(key not in output for _, key in KEYS)
