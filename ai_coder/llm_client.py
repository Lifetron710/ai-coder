# Author: Tony Yuxiang Pan | Student ID: 11233108
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/llm_client.py — Send DeepSeek requests and account for each attempt.
"""Shared asynchronous model client for all agents in a run."""

from __future__ import annotations

import asyncio
import json
import random
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from .config import Settings
from .key_pool import KeyPool, NoKeyAvailableError
from .run_store import RunLogger
from .usage import CallRecord, UsageTracker


@dataclass
class RawResponse:
    """Text and provider-reported counters from a single transport request."""

    text: str
    prompt_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None

    def reported_total(self) -> int | None:
        """Prefer the provider's inclusive total, preserving an explicit zero."""
        if self.total_tokens is not None:
            return self.total_tokens
        known = [n for n in (self.prompt_tokens, self.output_tokens) if n is not None]
        return sum(known) if known else None

    def has_complete_usage(self) -> bool:
        return self.total_tokens is not None or (self.prompt_tokens is not None and self.output_tokens is not None)

    def require_text(self) -> RawResponse:
        """Carry billed usage into the retry path when the model returns no text."""
        if self.text and self.text.strip():
            return self
        error = TransportError("The model returned no text.", None, True, False, False,
                               not self.has_complete_usage())
        error.response = self
        raise error


class TransportError(Exception):
    """A request failed, with facts needed for accounting and key failover."""

    def __init__(self, message: str, status_code: int | None, retryable: bool,
                 rate_limited: bool, invalid_key: bool, unknown_usage: bool) -> None:
        """Store classification separately from the human-readable diagnostic."""
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.rate_limited = rate_limited
        self.invalid_key = invalid_key
        self.unknown_usage = unknown_usage
        self.response: RawResponse | None = None


class _RequestBuildError(TransportError):
    """A request could not be built, so it contributes no usage."""


class Transport(Protocol):
    """Send one request per invocation, allowing tests to supply offline replies."""

    async def send(
        self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
        json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float,
    ) -> RawResponse:
        """Return a single response or raise a classified transport failure."""
        ...


def _http_failure(status: int) -> TransportError:
    """Classify HTTP rejections without retaining response bodies or headers."""
    limited = status == 429
    invalid = status in (401, 402, 403)
    detail = {
        401: "DeepSeek rejected the API key.",
        403: "DeepSeek denied access for this API key.",
        402: "The DeepSeek account has insufficient balance.",
    }.get(status, "DeepSeek rejected the request.")
    return TransportError(f"{detail} (HTTP {status})", status, limited or 500 <= status < 600,
                          limited, invalid, False)


def _chat_response(body: dict) -> RawResponse:
    """Read final content and inclusive token counts from a non-streamed completion."""
    usage = body.get("usage") or {}
    counts = [usage.get(name) for name in ("prompt_tokens", "completion_tokens", "total_tokens")]
    if any(n is not None and (type(n) is not int or n < 0) for n in counts):
        raise ValueError("Invalid token count.")
    choices = body.get("choices") or []
    message = (choices[0].get("message") or {}) if choices else {}
    content = message.get("content")
    return RawResponse(content if isinstance(content, str) else "", *counts).require_text()


class DeepSeekTransport:
    """Share an HTTP connection pool, attaching the leased key only to its request."""

    def __init__(self) -> None:
        """Open the HTTP client lazily so configuration checks work offline."""
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        """Release pooled connections after a run."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send(
        self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
        json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float,
    ) -> RawResponse:
        """Send one authenticated chat completion under a single wall-clock deadline."""
        if json_mode:
            system_instruction += "\nReturn only valid JSON."
        payload = {
            "model": model_id,
            "messages": [{"role": "system", "content": system_instruction},
                         {"role": "user", "content": prompt}],
            "max_tokens": max_output_tokens,
            "temperature": temperature,
            # DeepSeek only applies the caller's temperature in non-thinking mode.
            "thinking": {"type": "disabled"},
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            if not model_id.strip() or timeout_s <= 0:
                raise ValueError("A model ID and positive timeout are required.")
            if self._client is None:
                self._client = httpx.AsyncClient()
            request = self._client.build_request(
                "POST", "https://api.deepseek.com/chat/completions", json=payload,
                headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout_s,
            )
        except Exception:
            # Never chain a credential-bearing exception into a public diagnostic.
            request = None
        if request is None:
            raise _RequestBuildError("Cannot build the DeepSeek request. Check the model ID and settings.",
                                     None, False, False, False, False)

        try:
            async with asyncio.timeout(timeout_s):
                response = await self._client.send(request)
        except (httpx.TimeoutException, TimeoutError):
            failure = "DeepSeek request timed out."
        except httpx.RequestError:
            failure = "DeepSeek response unavailable."
        else:
            failure = None
        if failure:
            raise TransportError(failure, None, True, False, False, True)
        if not response.is_success:
            raise _http_failure(response.status_code)
        try:
            return _chat_response(response.json())
        except (ValueError, TypeError, AttributeError, KeyError):
            pass
        raise TransportError("DeepSeek returned a malformed completion.", None, True, False, False, True)


class LLMError(RuntimeError):
    """Generation stopped at this agent and can be correlated with its last call."""

    def __init__(self, agent: str, call_id: str, detail: str) -> None:
        """Expose structured identifiers for the coordinator and a safe GUI message."""
        self.agent = agent
        self.call_id = call_id
        self.detail = detail
        super().__init__(f"{agent} ({call_id}): {detail}")


class InvalidModelOutput(LLMError):
    """The provider responded, but its output failed JSON or schema validation."""


@dataclass
class LLMResult:
    """The successful response and identifiers for its accounting entry."""

    text: str
    call_id: str
    key_label: str
    attempts: int
    total_tokens: int | None


def _parse_json(text: str) -> Any:
    """Decode an outer object or array, allowing Markdown fences and surrounding prose."""
    fence = re.search(r"(?:^|\n)[ \t]*```(?:json)?[ \t]*\r?\n", text, re.IGNORECASE)
    content = text[fence.end():] if fence else text
    start = re.search(r"[\[{]", content)
    if start is None:
        raise ValueError("Expected a JSON object or array.")
    # raw_decode respects nested containers and quoted braces. Starting at
    # the first container prevents accepting a fragment of a broken plan.
    return json.JSONDecoder().raw_decode(content, start.start())[0]


class InstrumentedLLMClient:
    """Send with the user's preferred available key and persist usage before any retry."""

    def __init__(self, settings: Settings, tracker: UsageTracker, key_pool: KeyPool | None = None,
                 logger: RunLogger | None = None, transport: Transport | None = None) -> None:
        """Share the tracker and pool across all workers belonging to the same run."""
        self.settings = settings
        self.tracker = tracker
        self.key_pool = key_pool if key_pool is not None else KeyPool(settings.api_keys, settings.key_cooldown_s)
        self.logger = logger
        self.transport = transport if transport is not None else DeepSeekTransport()

    def _safe_detail(self, message: str, key: str = "") -> str:
        """Redact configured and leased keys before exposing any diagnostic."""
        keys = {value for _, value in self.settings.api_keys} | {key}
        for value in sorted(filter(None, keys), key=len, reverse=True):
            message = message.replace(value, "[redacted]")
        return message[:1000]

    def _record(self, agent: str, call_id: str, key_label: str, attempt: int,
                response: RawResponse | None, error: TransportError | None, detail: str | None) -> None:
        """Record once at the end of each send, before retrying or propagating cancellation."""
        total = response.reported_total() if response is not None else None
        if error is not None:
            status = "error_unknown_usage" if error.unknown_usage else "error"
        else:
            status = "ok" if response is not None and response.has_complete_usage() else "ok_no_usage"
        self.tracker.record(CallRecord(
            call_id=call_id, timestamp=datetime.now(timezone.utc).isoformat(), agent=agent,
            model_id=self.settings.model_id, key_label=key_label, attempt=attempt, status=status,
            prompt_tokens=response.prompt_tokens if response else None,
            output_tokens=response.output_tokens if response else None,
            total_tokens=response.total_tokens if response else None, error=detail,
        ))
        if self.logger is not None:
            self.logger.log("llm_call", call_id=call_id, agent=agent, model_id=self.settings.model_id,
                            key_label=key_label, attempt=attempt, status=status, total_tokens=total)
            if status in ("ok_no_usage", "error_unknown_usage"):
                self.logger.log("usage_partial", call_id=call_id, agent=agent, status=status)

    async def generate(
        self, *, agent: str, system_instruction: str, prompt: str, json_mode: bool = False,
        temperature: float | None = None, max_output_tokens: int | None = None,
    ) -> LLMResult:
        """Retry transient failures with backoff and obtain a fresh lease for each send."""
        call_id = ""
        detail = "No model attempts are configured."
        for attempt in range(1, self.settings.llm_max_attempts + 1):
            try:
                lease = self.key_pool.acquire()
                while lease.wait_s:
                    await asyncio.sleep(lease.wait_s)
                    # Other workers can change availability while this task sleeps.
                    # Select again so a recovered primary takes priority.
                    lease = self.key_pool.acquire()
            except NoKeyAvailableError:
                detail = "No usable DeepSeek API keys remain."
                break
            call_id = f"{agent}-{secrets.token_hex(4)}"
            error = None
            try:
                response = await self.transport.send(
                    api_key=lease.key, model_id=self.settings.model_id, system_instruction=system_instruction,
                    prompt=prompt, json_mode=json_mode, timeout_s=self.settings.llm_timeout_s,
                    temperature=self.settings.temperature if temperature is None else temperature,
                    max_output_tokens=self.settings.max_output_tokens if max_output_tokens is None else max_output_tokens,
                )
                response.require_text()
            except _RequestBuildError as exc:
                detail = self._safe_detail(str(exc), lease.key)
                break
            except asyncio.CancelledError:
                error = TransportError("Cancelled during model request.", None, False, False, False, True)
                self._record(agent, call_id, lease.label, attempt, None, error, str(error))
                raise
            except TransportError as exc:
                error = exc
            except (ConnectionError, TimeoutError):
                error = TransportError("Connection lost or timed out.", None, True, False, False, True)
            except Exception:
                # Third-party transports may fail without a classified response.
                # Avoid logging their exception text or exposing its credential-bearing cause.
                error = TransportError("Transport failed without a response.", None, False, False, False, True)
            if error is None:
                self._record(agent, call_id, lease.label, attempt, response, None, None)
                self.key_pool.mark_success(lease.label)
                return LLMResult(response.text, call_id, lease.label, attempt, response.reported_total())

            detail = self._safe_detail(str(error), lease.key)
            self._record(agent, call_id, lease.label, attempt, error.response, error, detail)
            if error.invalid_key:
                self.key_pool.mark_invalid(lease.label)
                continue
            if error.rate_limited:
                self.key_pool.mark_rate_limited(lease.label)
            if not error.retryable:
                break
            if attempt < self.settings.llm_max_attempts:
                await asyncio.sleep(2 ** (attempt - 1) + random.uniform(0, 0.5))
        raise LLMError(agent, call_id, detail)

    async def generate_json(
        self, *, agent: str, system_instruction: str, prompt: str,
        validator: Callable[[Any], list[str]] | None = None, max_repairs: int = 1,
    ) -> tuple[Any, LLMResult]:
        """Validate the outer JSON and account for each repair as a fresh generation."""
        if max_repairs < 0:
            raise ValueError("max_repairs must be nonnegative")
        request = prompt
        for _ in range(max_repairs + 1):
            result = await self.generate(agent=agent, system_instruction=system_instruction, prompt=request, json_mode=True)
            try:
                value = _parse_json(result.text)
                problems = validator(value) if validator is not None else []
            except (ValueError, TypeError, KeyError) as exc:
                problems = [str(exc)]
            if not problems:
                return value, result
            detail = self._safe_detail("\n".join(problems))
            request = (f"{prompt}\n\nPrevious response:\n{result.text}\n\nErrors:\n{detail}"
                       "\nReturn corrected JSON only.")
        raise InvalidModelOutput(agent, result.call_id, detail)
