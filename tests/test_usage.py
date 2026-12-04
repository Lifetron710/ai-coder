# Author: Tony Yuxiang Pan | Student ID: 11233108
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_usage.py — Verify request accounting and provider behavior offline.
"""Exercise usage through the same client used by the agents."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from ai_coder.config import Settings
from ai_coder.key_pool import KeyPool
from ai_coder.llm_client import (
    DeepSeekTransport, InstrumentedLLMClient, LLMError, LLMResult, RawResponse, TransportError,
)
from ai_coder.run_store import RunLogger
from ai_coder.usage import UsageTracker
from tests.fakes import FakeTransport


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Make a personal primary and optional spare without reading real credentials."""
    return Settings("offline", (("primary", "fixture-main"), ("backup", "fixture-spare")), tmp_path, tmp_path)


async def ask(client: InstrumentedLLMClient, agent: str = "coding_agent_1") -> LLMResult:
    """Use a fixed prompt so only request scheduling affects the ledger."""
    return await client.generate(agent=agent, system_instruction=agent, prompt="hello")


def test_key_disabled_while_waiting_is_never_sent(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second worker can disable the last cooling key while this worker waits for it."""
    pool = KeyPool(settings.api_keys[:1])
    pool.mark_rate_limited("primary")

    async def disable_during_wait(_: float) -> None:
        """Simulate another outstanding request returning an invalid-key error."""
        pool.mark_invalid("primary")

    monkeypatch.setattr(asyncio, "sleep", disable_during_wait)
    tracker = UsageTracker(None)
    fake = FakeTransport(["unexpected request"])
    client = InstrumentedLLMClient(settings, tracker, key_pool=pool, transport=fake)
    with pytest.raises(LLMError):
        asyncio.run(ask(client))
    assert fake.key_labels == [] and tracker.usage_report() == {}


def test_concurrent_requests_persist_exact_aggregates(settings: Settings, tmp_path: Path) -> None:
    """Share the client across eight tasks and verify all healthy requests use the primary."""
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
    assert transport.key_labels == ["primary"] * 8
    assert json.loads((tmp_path / "usage.json").read_text("utf-8")) == {
        "offline": {"numApiCalls": 8, "totalTokens": 72},
    }
    saved = UsageTracker.load(tmp_path)
    assert saved["keys"] == {"primary": {"numApiCalls": 8, "totalTokens": 72}}
    assert saved["meta"]["by_agent"]["coding_agent_1"] == {"numApiCalls": 4, "totalTokens": 36}


def test_http_retry_and_missing_usage(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Count a 429 and its successful retry, identifying only the tokenless response as partial."""
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    secret = settings.api_keys[0][1]
    transport = FakeTransport([TransportError(secret, 429, True, True, False, False), "ok"], usage=None)
    tracker = UsageTracker(tmp_path)
    client = InstrumentedLLMClient(settings, tracker, logger=RunLogger(tmp_path), transport=transport)
    result = asyncio.run(ask(client))
    assert result.attempts == 2 and result.key_label == "backup"
    assert tracker.by_key() == {"primary": {"numApiCalls": 1, "totalTokens": 0},
                                "backup": {"numApiCalls": 1, "totalTokens": 0}}
    assert tracker.usage_report() == {"offline": {"numApiCalls": 2, "totalTokens": 0}}
    assert tracker.is_partial() and tracker.partial_call_ids() == [result.call_id]
    calls = UsageTracker.load(tmp_path)["meta"]["calls"]
    assert [call["status"] for call in calls] == ["error", "ok_no_usage"]
    events = [json.loads(line) for line in (tmp_path / "run_log.jsonl").read_text("utf-8").splitlines()]
    assert [e["call_id"] for e in events if e["event"] == "usage_partial"] == [result.call_id]
    assert secret not in json.dumps([calls, events])


def test_invalid_primary_fails_over_for_later_requests(settings: Settings) -> None:
    """Disable a rejected primary once, then use the backup for the retry and next request."""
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
    assert fake.key_labels == ["primary", "backup", "backup"]
    assert tracker.by_key() == {"primary": {"numApiCalls": 1, "totalTokens": 0},
                                "backup": {"numApiCalls": 2, "totalTokens": 10}}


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
    assert value == [{"item": "}"}] and result.key_label == "primary"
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


@pytest.fixture
def mock_deepseek(monkeypatch: pytest.MonkeyPatch):
    """Replace the network boundary and capture requests sent by the real client."""
    def respond(*replies: tuple[int, dict]) -> list[httpx.Request]:
        requests = []
        responses = iter(replies)

        async def serve(transport: object, request: httpx.Request) -> httpx.Response:
            requests.append(request)
            code, body = next(responses)
            return httpx.Response(code, json=body)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
        return requests

    return respond


@pytest.mark.parametrize(("code", "flags"), [
    (429, (True, True, False)),
    (401, (False, False, True)),
    (403, (False, False, True)),
    (502, (True, False, False)),
    (402, (False, False, True)),
    (422, (False, False, False)),
    (400, (False, False, False)),
])
def test_http_errors_are_classified_and_safe(code, flags, mock_deepseek) -> None:
    """Classify by status and discard potentially sensitive error bodies."""
    secret = "sensitive-fixture-key"
    requests = mock_deepseek((code, {"error": {"message": secret}}))

    async def send() -> None:
        async with aclosing(DeepSeekTransport()) as transport:
            await transport.send(api_key=secret, model_id="test", system_instruction="",
                                 prompt="hi", json_mode=False, temperature=0.2,
                                 max_output_tokens=128, timeout_s=5)

    with pytest.raises(TransportError) as exc:
        asyncio.run(send())
    failure = exc.value
    assert len(requests) == 1
    assert (failure.retryable, failure.rate_limited, failure.invalid_key) == flags
    assert failure.status_code == code and not failure.unknown_usage
    assert secret not in str(failure)
    assert failure.__cause__ is None and failure.__context__ is None


def test_chat_request_and_billed_empty_answer(settings, monkeypatch, mock_deepseek) -> None:
    """Retry blank final content, even with reasoning present, and count both replies."""
    usage = {"prompt_tokens": 2, "completion_tokens": 4,
             "completion_tokens_details": {"reasoning_tokens": 3}}
    requests = mock_deepseek(
        (200, {"choices": [{"message": {"content": "", "reasoning_content": "private"}}], "usage": usage}),
        (200, {"choices": [{"message": {"content": '{"ready": true}'}}], "usage": usage}),
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tracker = UsageTracker(None)

    async def generate() -> None:
        client = InstrumentedLLMClient(settings, tracker)
        async with aclosing(client.transport):
            value, result = await client.generate_json(agent="tester", system_instruction="Be brief.",
                                                       prompt="Are you ready?")
        assert value == {"ready": True}
        assert result.total_tokens == 6 and result.attempts == 2

    asyncio.run(generate())
    assert len(requests) == 2
    for request in requests:
        assert request.method == "POST" and str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["Authorization"] == "Bearer fixture-main"
        body = json.loads(request.content)
        assert body["model"] == "offline" and body["max_tokens"] == 32768
        assert body["temperature"] == 0.2 and body["thinking"] == {"type": "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        system, user = body["messages"]
        assert system["role"] == "system" and "Be brief." in system["content"]
        assert "json" in system["content"].lower()
        assert user == {"role": "user", "content": "Are you ready?"}
    assert tracker.usage_report() == {"offline": {"numApiCalls": 2, "totalTokens": 12}}
    assert not tracker.is_partial()


def test_chat_failover_and_usage(settings, tmp_path, monkeypatch, mock_deepseek) -> None:
    """Distinguish unsent requests, HTTP rejections, malformed replies, and success."""
    choices = [{"message": {"content": "ready"}}]
    requests = mock_deepseek(
        (401, {"error": {"message": "invalid credential"}}),
        (200, {"choices": choices, "usage": {"total_tokens": "invalid integer"}}),
        (200, {"choices": choices, "usage": {"total_tokens": 8}}),
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    tracker = UsageTracker(tmp_path)

    async def run_scenario() -> None:
        async with aclosing(DeepSeekTransport()) as transport:
            invalid = InstrumentedLLMClient(replace(settings, model_id=""), tracker, transport=transport)
            with pytest.raises(LLMError):
                await ask(invalid)
            assert not requests and tracker.usage_report() == {}
            client = InstrumentedLLMClient(settings, tracker, transport=transport)
            assert (await ask(client)).text == "ready"

    asyncio.run(run_scenario())
    calls = UsageTracker.load(tmp_path)["meta"]["calls"]
    assert [req.headers["Authorization"] for req in requests] == [
        "Bearer fixture-main", "Bearer fixture-spare", "Bearer fixture-spare",
    ]
    assert all("response_format" not in json.loads(req.content) for req in requests)
    assert [call["status"] for call in calls] == ["error", "error_unknown_usage", "ok"]
    assert tracker.partial_call_ids() == [calls[1]["call_id"]]
    assert tracker.usage_report() == {"offline": {"numApiCalls": 3, "totalTokens": 8}}


def test_balance_failover_preserves_partial_usage(settings, tmp_path, mock_deepseek) -> None:
    choices = [{"message": {"content": "ready"}}]
    requests = mock_deepseek(
        (402, {}),
        (200, {"choices": choices, "usage": {"prompt_tokens": 15}}),
    )
    tracker = UsageTracker(tmp_path)

    async def scenario():
        async with aclosing(DeepSeekTransport()) as transport:
            return await ask(InstrumentedLLMClient(settings, tracker, transport=transport))

    result = asyncio.run(scenario())
    assert result.key_label == "backup"
    assert len(requests) == 2
    assert tracker.usage_report() == {"offline": {"numApiCalls": 2, "totalTokens": 15}}
    assert tracker.partial_call_ids() == [result.call_id]
