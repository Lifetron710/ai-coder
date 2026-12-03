# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/llm_client.py — Send Gemini requests and account for each attempt.
"""Shared asynchronous model client for all agents in a run."""

from __future__ import annotations

import asyncio
import json
import random
import re
import secrets
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, TYPE_CHECKING

from .config import Settings
from .key_pool import KeyPool, NoKeyAvailableError
from .run_store import RunLogger
from .usage import CallRecord, UsageTracker

if TYPE_CHECKING:
    from google import genai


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

    def require_text(self) -> RawResponse:
        """Carry billed usage into the retry path when the model returns no text."""
        if self.text and self.text.strip():
            return self
        error = TransportError("The model returned no text.", None, True, False, False,
                               self.reported_total() is None)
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
    """Local SDK configuration failed before a request could be sent."""

    def __init__(self) -> None:
        """Omit SDK arguments and headers from the public error message."""
        super().__init__("Cannot build the Gemini request. Check the SDK, model ID and settings.",
                         None, False, False, False, False)


class _CancelledBeforeSend(asyncio.CancelledError):
    """A cancelled SDK operation never reached the HTTP transport."""


# Each worker may enter the SDK at the same time. wait_for can run it in a
# child task, so keep a per-call Event inherited through the task context.
_dispatch_event: ContextVar[asyncio.Event] = ContextVar("gemini_dispatch_event")


async def _mark_dispatched(request: Any) -> None:
    """Mark the HTTP attempt without retaining any of the request or its headers."""
    _dispatch_event.get().set()


class Transport(Protocol):
    """Send one request per invocation, allowing tests to supply offline replies."""

    async def send(
        self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
        json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float,
    ) -> RawResponse:
        """Return a single response or raise a classified transport failure."""
        ...


def _sdk_failure(exc: Exception, dispatched: bool | None) -> TransportError:
    """Classify SDK failures without propagating their URLs, headers or payloads."""
    from google.genai import errors

    if isinstance(exc, errors.APIError):
        code = exc.code
        description = str(exc).lower().replace("_", " ")
        limited = code == 429 or "resource exhausted" in description
        invalid = code in (401, 403) or (code == 400 and "api key" in description)
        retryable = limited or (isinstance(code, int) and 500 <= code < 600)
        detail = f"Gemini rejected the request (HTTP {code})."
        if invalid:
            detail = f"Gemini rejected the API key (HTTP {code})."
        return TransportError(detail, code, retryable, limited, invalid, False)
    if dispatched is False:
        return _RequestBuildError()
    if dispatched is None:
        # SDK versions without HTTP hooks validate both input and output with
        # Pydantic. An invalid response model or JSON body proves a request ran.
        bad_response = (isinstance(exc, json.JSONDecodeError)
                        or "Response" in getattr(exc, "title", ""))
        if isinstance(exc, (TypeError, ValueError)) and not bad_response:
            return _RequestBuildError()
    # The async HTTP backend can lose a response after Gemini receives the
    # request. In that case the provider may have billed unreported tokens.
    detail = "Gemini request timed out." if isinstance(exc, TimeoutError) else "Gemini response unavailable."
    return TransportError(detail, None, True, False, False, True)


class GeminiTransport:
    """Reuse one SDK client per key while leaving retries to the instrumented client."""

    def __init__(self) -> None:
        """Create clients lazily so setup checks without credentials stay offline."""
        self._clients: dict[str, genai.Client] = {}
        self._http_client: Any = None

    def _client(self, api_key: str) -> genai.Client:
        """Cache each authenticated SDK client and share its credential-free HTTP pool."""
        from google import genai
        from google.genai import types

        if api_key not in self._clients:
            options: dict[str, Any] = {}
            if hasattr(types, "HttpRetryOptions"):
                options["retry_options"] = types.HttpRetryOptions(attempts=1)
            if "httpx_async_client" in types.HttpOptions.model_fields:
                # Use the SDK's public HTTP hook even if its optional aiohttp
                # backend is installed. This distinguishes local validation from
                # decoding a malformed response after a billable HTTP attempt.
                if self._http_client is None:
                    try:
                        from httpx import AsyncClient
                    except ImportError:
                        from httpx2 import AsyncClient
                    self._http_client = AsyncClient(event_hooks={"request": [_mark_dispatched]})
                options["httpx_async_client"] = self._http_client
            self._clients[api_key] = genai.Client(api_key=api_key, vertexai=False,
                                                  http_options=types.HttpOptions(**options))
        return self._clients[api_key]

    async def aclose(self) -> None:
        """Release cached SDK clients and their shared HTTP connection pool after a run."""
        try:
            for client in self._clients.values():
                if hasattr(client.aio, "aclose"):
                    await client.aio.aclose()
                if hasattr(client, "close"):
                    client.close()
        finally:
            self._clients.clear()
            if self._http_client is not None:
                await self._http_client.aclose()
                self._http_client = None

    async def send(
        self, *, api_key: str, model_id: str, system_instruction: str, prompt: str,
        json_mode: bool, temperature: float, max_output_tokens: int, timeout_s: float,
    ) -> RawResponse:
        """Send once with a deadline and retain every available provider counter."""
        try:
            from google.genai import types

            config = {"system_instruction": system_instruction, "temperature": temperature,
                      "max_output_tokens": max_output_tokens}
            if json_mode:
                config["response_mime_type"] = "application/json"
            if "automatic_continuation" in types.GenerateContentConfig.model_fields:
                # Newer SDKs can issue further requests for continuation tokens.
                config["automatic_continuation"] = False
            if timeout_s <= 0:
                raise ValueError("A positive timeout is required.")
            request = self._client(api_key).aio.models.generate_content(
                model=model_id, contents=prompt, config=types.GenerateContentConfig(**config),
            )
        except Exception:
            request = None
        if request is None:
            # Raising outside the handler removes even a sensitive __context__.
            raise _RequestBuildError()

        dispatched = asyncio.Event()
        context_token = _dispatch_event.set(dispatched)
        try:
            response = await asyncio.wait_for(request, timeout=timeout_s)
        except asyncio.CancelledError:
            if self._http_client is not None and not dispatched.is_set():
                raise _CancelledBeforeSend() from None
            raise
        except Exception as exc:
            failure = _sdk_failure(exc, dispatched.is_set() if self._http_client is not None else None)
        else:
            failure = None
        finally:
            _dispatch_event.reset(context_token)
        if failure is not None:
            raise failure

        metadata = getattr(response, "usage_metadata", None)
        prompt_count = getattr(metadata, "prompt_token_count", None)
        candidates = getattr(metadata, "candidates_token_count", None)
        thoughts = getattr(metadata, "thoughts_token_count", None)
        total = getattr(metadata, "total_token_count", None)
        if total is None:
            components = [n for n in (prompt_count, candidates, thoughts) if n is not None]
            total = sum(components) if components else None
        try:
            text = response.text or ""
        except (AttributeError, ValueError):
            text = ""
        return RawResponse(text, prompt_count, candidates, total).require_text()


class LLMError(RuntimeError):
    """Generation stopped at this agent and can be correlated with its last call."""

    def __init__(self, agent: str, call_id: str, detail: str) -> None:
        """Expose structured identifiers for the coordinator and a safe GUI message."""
        self.agent = agent
        self.call_id = call_id
        self.detail = detail
        super().__init__(f"{agent} ({call_id}): {detail}")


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
        self.transport = transport if transport is not None else GeminiTransport()

    async def aclose(self) -> None:
        """Close the underlying transport if it manages async HTTP resources."""
        close_fn = getattr(self.transport, "aclose", None)
        if callable(close_fn):
            await close_fn()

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
            status = "ok_no_usage" if total is None else "ok"
        self.tracker.record(CallRecord(
            call_id=call_id, timestamp=datetime.now(timezone.utc).isoformat(), agent=agent,
            model_id=self.settings.model_id, key_label=key_label, attempt=attempt, status=status,
            prompt_tokens=response.prompt_tokens if response else None,
            output_tokens=response.output_tokens if response else None, total_tokens=total, error=detail,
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
                    # Re-acquire so another ready key can be selected.
                    lease = self.key_pool.acquire()
            except NoKeyAvailableError:
                detail = "No usable Gemini API keys remain."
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
            except _CancelledBeforeSend:
                raise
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
                if hasattr(self.key_pool, "mark_success"):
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
        raise LLMError(agent, result.call_id, detail)
