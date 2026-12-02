# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_usage.py — Verify request accounting and provider behavior offline.
"""Exercise usage through the same client used by the agents."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from google import genai
from google.genai import errors, types

from ai_coder.config import Settings
from ai_coder.key_pool import KeyPool
from ai_coder.llm_client import (
    GeminiTransport, InstrumentedLLMClient, LLMError, LLMResult, RawResponse, TransportError,
)
from ai_coder.run_store import RunLogger
from ai_coder.usage import UsageTracker
from tests.fakes import FakeTransport


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Make four student fixture keys without reading real credentials."""
    return Settings(
        "offline",
        (
            ("student_1", "fixture-key-1"),
            ("student_2", "fixture-key-2"),
            ("student_3", "fixture-key-3"),
            ("student_4", "fixture-key-4"),
        ),
        tmp_path,
        tmp_path,
    )


async def ask(client: InstrumentedLLMClient, agent: str = "coding_agent_1") -> LLMResult:
    """Use a fixed prompt so only request scheduling affects the ledger."""
    return await client.generate(agent=agent, system_instruction=agent, prompt="hello")


def test_key_disabled_while_waiting_is_never_sent(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second worker can disable the last cooling key while this worker waits for it."""
    pool = KeyPool(settings.api_keys[:1])
    pool.mark_rate_limited("student_1")

    async def disable_during_wait(_: float) -> None:
        """Simulate another outstanding request returning an invalid-key error."""
        pool.mark_invalid("student_1")

    monkeypatch.setattr(asyncio, "sleep", disable_during_wait)
    tracker = UsageTracker(None)
    fake = FakeTransport(["unexpected request"])
    client = InstrumentedLLMClient(settings, tracker, key_pool=pool, transport=fake)
    with pytest.raises(LLMError):
        asyncio.run(ask(client))
    assert fake.key_labels == [] and tracker.usage_report() == {}


def test_concurrent_requests_persist_exact_aggregates(settings: Settings, tmp_path: Path) -> None:
    """Share the client across eight tasks and verify usage spreads evenly across all four keys."""
    transport = FakeTransport(["ok"] * 8, usage=(2, 3, 9),
                              key_labels={key: label for label, key in settings.api_keys})
    tracker = UsageTracker(tmp_path)
    client = InstrumentedLLMClient(settings, tracker, transport=transport)

    async def run_all() -> list[LLMResult]:
        """Schedule eight callers in the same event loop."""
        return await asyncio.gather(*(ask(client, f"coding_agent_{n % 2 + 1}") for n in range(8)))

    results = asyncio.run(run_all())
    assert len({r.call_id for r in results}) == 8
    assert all(re.fullmatch(r"coding_agent_[12]-[0-9a-f]{8}", r.call_id) for r in results)
    assert transport.key_labels == [
        "student_1", "student_2", "student_3", "student_4",
        "student_1", "student_2", "student_3", "student_4",
    ]
    assert json.loads((tmp_path / "usage.json").read_text("utf-8")) == {
        "offline": {"numApiCalls": 8, "totalTokens": 72},
    }
    saved = UsageTracker.load(tmp_path)
    assert saved["keys"] == {f"student_{i}": {"numApiCalls": 2, "totalTokens": 18} for i in range(1, 5)}
    assert saved["meta"]["by_agent"]["coding_agent_1"] == {"numApiCalls": 4, "totalTokens": 36}


def test_http_retry_and_missing_usage(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count a 429 and its successful retry, identifying only the tokenless response as partial."""
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    secret = settings.api_keys[0][1]
    transport = FakeTransport(
        [TransportError(secret, 429, True, True, False, False), "ok"],
        usage=None,
        key_labels={key: label for label, key in settings.api_keys},
    )
    tracker = UsageTracker(tmp_path)
    client = InstrumentedLLMClient(settings, tracker, logger=RunLogger(tmp_path), transport=transport)
    result = asyncio.run(ask(client))
    assert result.attempts == 2 and result.key_label == "student_2"
    assert tracker.by_key() == {"student_1": {"numApiCalls": 1, "totalTokens": 0},
                                "student_2": {"numApiCalls": 1, "totalTokens": 0}}
    assert tracker.usage_report() == {"offline": {"numApiCalls": 2, "totalTokens": 0}}
    assert tracker.is_partial() and tracker.partial_call_ids() == [result.call_id]
    calls = UsageTracker.load(tmp_path)["meta"]["calls"]
    assert [call["status"] for call in calls] == ["error", "ok_no_usage"]
    events = [json.loads(line) for line in (tmp_path / "run_log.jsonl").read_text("utf-8").splitlines()]
    assert [e["call_id"] for e in events if e["event"] == "usage_partial"] == [result.call_id]
    assert secret not in json.dumps([calls, events])


def test_invalid_key_fails_over_for_later_requests(settings: Settings) -> None:
    """Disable a rejected key once, then rotate across the remaining healthy student keys."""
    fake = FakeTransport(
        [TransportError("invalid key", 403, False, False, True, False), "ok", "ok"],
        key_labels={key: label for label, key in settings.api_keys},
    )
    tracker = UsageTracker(None)
    client = InstrumentedLLMClient(settings, tracker, transport=fake)

    async def run_requests() -> None:
        """Use the same run's key pool across two separate generation calls."""
        assert (await ask(client)).attempts == 2
        assert (await ask(client)).attempts == 1

    asyncio.run(run_requests())
    assert fake.key_labels == ["student_1", "student_2", "student_3"]
    assert tracker.by_key() == {"student_1": {"numApiCalls": 1, "totalTokens": 0},
                                "student_2": {"numApiCalls": 1, "totalTokens": 5},
                                "student_3": {"numApiCalls": 1, "totalTokens": 5}}


def test_json_repairs_and_outer_document(settings: Settings, tmp_path: Path) -> None:
    """Retry syntax and validation failures and decode fenced JSON with surrounding commentary."""
    prompts: list[str] = []
    replies = iter(['{"items": [{"inside": 1}]', '[]',
                    'The answer is below.\n```json\n[{"item": "}"}]\n```\nDone.'])

    def reply(hint: str, prompt: str) -> str:
        """Keep repair prompts so each round can be checked against its error."""
        assert hint == "testing_agent"
        prompts.append(prompt)
        return next(replies)

    tracker = UsageTracker(tmp_path)
    client = InstrumentedLLMClient(settings, tracker, transport=FakeTransport(reply, usage=(3, 2, None)))
    value, result = asyncio.run(client.generate_json(
        agent="testing_agent", system_instruction="testing_agent", prompt="build a list",
        validator=lambda value: [] if isinstance(value, list) and value else ["expected a nonempty list"],
        max_repairs=2,
    ))
    assert value == [{"item": "}"}] and result.key_label == "student_3"
    assert len(prompts) == 3 and "expected a nonempty list" in prompts[2]
    assert "build a list" in prompts[2] and "corrected JSON only" in prompts[2]
    assert tracker.usage_report() == {"offline": {"numApiCalls": 3, "totalTokens": 15}}


def test_repairs_are_bounded(settings: Settings) -> None:
    """Keep both sent requests in the report when the repair also produces invalid JSON."""
    tracker = UsageTracker(None)
    client = InstrumentedLLMClient(settings, tracker, transport=FakeTransport(["bad", "bad again"]))
    with pytest.raises(LLMError) as exc:
        asyncio.run(client.generate_json(agent="planner", system_instruction="plan", prompt="JSON"))
    assert exc.value.call_id.startswith("planner-")
    assert tracker.usage_report()["offline"]["numApiCalls"] == 2


def test_cancelled_request_is_partial(settings: Settings) -> None:
    """Cancel after the send has started and preserve both cancellation and uncertain billing."""
    started = asyncio.Event()

    async def waiting_reply(**kwargs: object) -> RawResponse:
        """Signal dispatch and keep the request outstanding until cancellation."""
        started.set()
        await asyncio.Future()
        raise AssertionError("unreachable")

    tracker = UsageTracker(None)
    client = InstrumentedLLMClient(settings, tracker, transport=Mock(send=waiting_reply))

    async def cancel_sent_request() -> None:
        """Wait for dispatch so cancellation is distinguishable from a cooldown wait."""
        task = asyncio.create_task(ask(client))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_sent_request())
    assert tracker.usage_report() == {"offline": {"numApiCalls": 1, "totalTokens": 0}}
    assert len(tracker.partial_call_ids()) == 1


@pytest.mark.parametrize(("code", "status", "message", "flags"), [
    (429, "RESOURCE_EXHAUSTED", "limited", (True, True, False)),
    (400, "RESOURCE_EXHAUSTED", "limited", (True, True, False)),
    (400, "INVALID_ARGUMENT", "API_KEY_INVALID", (False, False, True)),
    (403, "PERMISSION_DENIED", "denied", (False, False, True)),
    (502, "UNAVAILABLE", "upstream", (True, False, False)),
    (404, "NOT_FOUND", "model not found", (False, False, False)),
])
def test_sdk_errors_are_classified_and_safe(
    code: int, status: str, message: str, flags: tuple[bool, bool, bool], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Translate real SDK exception types while discarding their potentially sensitive payloads."""
    secret = "sensitive-fixture-key"
    error = errors.APIError(code, {"error": {"status": status, "message": message + " " + secret}})
    client = Mock()
    client.aio.models.generate_content = AsyncMock(side_effect=error)
    monkeypatch.setattr(genai, "Client", Mock(return_value=client))
    with pytest.raises(TransportError) as exc:
        asyncio.run(GeminiTransport().send(api_key=secret, model_id="test", system_instruction="",
                    prompt="hi", json_mode=False, temperature=0.2, max_output_tokens=128, timeout_s=5))
    failure = exc.value
    assert (failure.retryable, failure.rate_limited, failure.invalid_key) == flags
    assert failure.status_code == code and not failure.unknown_usage
    assert secret not in str(failure)
    assert failure.__cause__ is None and failure.__context__ is None


def test_sdk_empty_response_retains_tokens(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preserve billed thought tokens on an empty answer, then retry on the healthy primary."""
    usage = SimpleNamespace(total_token_count=None, prompt_token_count=2,
                            candidates_token_count=None, thoughts_token_count=4)
    sdk = Mock()
    sdk.aio.models.generate_content = AsyncMock(side_effect=[
        SimpleNamespace(text=None, usage_metadata=usage),
        SimpleNamespace(text="answer", usage_metadata=usage),
    ])
    factory = Mock(return_value=sdk)
    monkeypatch.setattr(genai, "Client", factory)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tracker = UsageTracker(None)
    client = InstrumentedLLMClient(settings, tracker)
    result = asyncio.run(ask(client))
    assert result.total_tokens == 6 and result.attempts == 2
    assert tracker.usage_report() == {"offline": {"numApiCalls": 2, "totalTokens": 12}}
    assert not tracker.is_partial()
    if hasattr(types, "HttpRetryOptions"):
        assert factory.call_args.kwargs["http_options"].retry_options.attempts == 1
    config = sdk.aio.models.generate_content.call_args.kwargs["config"]
    assert config.response_mime_type is None
    if "automatic_continuation" in type(config).model_fields:
        assert config.automatic_continuation is False


def test_sdk_setup_failure_does_not_count_or_expose_key(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count zero API calls when local setup fails before generate_content can dispatch."""
    secret = settings.api_keys[0][1]
    monkeypatch.setattr(genai, "Client", Mock(side_effect=ValueError(secret)))
    tracker = UsageTracker(None)
    with pytest.raises(LLMError) as exc:
        asyncio.run(ask(InstrumentedLLMClient(settings, tracker)))
    assert tracker.usage_report() == {} and not tracker.is_partial()
    assert secret not in str(exc.value) and exc.value.__context__ is None


@pytest.mark.skipif("httpx_async_client" not in types.HttpOptions.model_fields,
                    reason="This SDK predates injectable HTTP clients.")
def test_real_sdk_counts_http_dispatches(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive real SDK validation and parsing, using only in-memory HTTP responses."""
    try:
        import httpx
    except ImportError:
        import httpx2 as httpx

    bad_usage = {"totalTokenCount": "invalid integer"}
    candidates = [{"content": {"parts": [{"text": "ready"}]}}]
    replies = iter([
        (503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "offline fixture"}}),
        (200, {"candidates": candidates, "usageMetadata": bad_usage}),
        (200, {"candidates": candidates, "usageMetadata": {"totalTokenCount": 8}}),
    ])
    requests: list[str] = []

    async def serve(transport: object, request: httpx.Request) -> httpx.Response:
        """Intercept the HTTP backend before any socket can open."""
        requests.append(request.method)
        code, body = next(replies)
        return httpx.Response(code, json=body)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tracker = UsageTracker(tmp_path)
    transport = GeminiTransport()

    async def run_scenario() -> None:
        """Compare local rejection, HTTP rejection, invalid response and success."""
        try:
            invalid = InstrumentedLLMClient(replace(settings, model_id=""), tracker, transport=transport)
            with pytest.raises(LLMError):
                await ask(invalid)
            assert not requests and tracker.usage_report() == {}
            client = InstrumentedLLMClient(settings, tracker, transport=transport)
            assert (await ask(client)).text == "ready"
        finally:
            await transport.aclose()

    asyncio.run(run_scenario())
    calls = UsageTracker.load(tmp_path)["meta"]["calls"]
    assert requests == ["POST", "POST", "POST"]
    assert [call["status"] for call in calls] == ["error", "error_unknown_usage", "ok"]
    assert tracker.partial_call_ids() == [calls[1]["call_id"]]
    assert tracker.usage_report() == {"offline": {"numApiCalls": 3, "totalTokens": 8}}
