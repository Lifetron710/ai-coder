# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/mcp_client.py — Exchange run artifacts through a private MCP subprocess.
"""Async client for an agent's role-bound MCP artifact handoff."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable, Iterable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, TypeVar

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import scrubbed_env
from .run_store import RunLogger

_T = TypeVar("_T")


class HandoffError(RuntimeError):
    """A failed MCP operation, with its agent role, tool, path, and detail."""

    def __init__(self, role: str, tool: str, path: str, detail: str) -> None:
        """Keep the failure fields available to the stage coordinator and GUI."""
        self.role, self.tool, self.path, self.detail = role, tool, path, detail
        super().__init__(f"{role} {tool}({path!r}): {detail}")


class ArtifactClient:
    """Own one MCP server. Enter and exit this context in the same asyncio task.

    The SDK owns AnyIO cancel scopes in the task that opens its streams. Each
    parallel agent therefore opens a separate client inside its own task.
    """

    def __init__(self, run_dir: Path, role: str, agent_name: str,
                 logger: RunLogger | None = None, timeout_s: float = 30.0) -> None:
        """Store one agent's startup arguments and per-request deadline."""
        self.run_dir = run_dir
        self.role = role
        self.agent_name = agent_name
        self.logger = logger
        self.timeout_s = timeout_s
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def __aenter__(self) -> ArtifactClient:
        """Launch the scrubbed subprocess and complete the MCP handshake."""
        if self._stack is not None:
            raise HandoffError(self.role, "initialize", "", "Client is already open")
        root = Path(__file__).resolve().parent.parent
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "ai_coder.mcp_server", "--run-dir", str(self.run_dir.resolve()),
                  "--role", self.role, "--agent-name", self.agent_name],
            env=scrubbed_env(),
            cwd=str(root),
        )
        stack = AsyncExitStack()
        try:
            reader, writer = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(reader, writer))
            await asyncio.wait_for(session.initialize(), self.timeout_s)
        except BaseException as exc:
            # __aexit__ is never called on a failed entry, including task cancellation.
            await stack.aclose()
            if not isinstance(exc, Exception):
                raise
            raise HandoffError(self.role, "initialize", "", str(exc) or type(exc).__name__) from exc
        self._stack, self._session = stack, session
        return self

    async def __aexit__(self, *exc: Any) -> None:
        """Close streams in their owning task while preserving the caller's error."""
        stack, self._stack, self._session = self._stack, None, None
        if stack is not None:
            await stack.aclose()

    async def _call(self, tool: str, path: str, arguments: dict[str, str],
                    decode: Callable[[str], _T]) -> _T:
        """Apply the deadline, translate protocol failures and log the handoff."""
        error = None
        try:
            if self._session is None:
                raise ValueError("Open the artifact client before calling tools")
            result = await asyncio.wait_for(self._session.call_tool(tool, arguments), self.timeout_s)
            # The wire field is isError. SDK 2.x exposes its Python name as is_error.
            is_error = result.is_error if hasattr(result, "is_error") else result.isError
            if len(result.content) != 1 or result.content[0].type != "text":
                raise ValueError("MCP server returned an invalid text response")
            payload = result.content[0].text
            if is_error:
                raise ValueError(payload.removeprefix(f"Error executing tool {tool}: "))
            return decode(payload)
        except asyncio.CancelledError:
            error = "MCP request cancelled"
            raise
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            raise HandoffError(self.role, tool, path, error) from exc
        finally:
            if self.logger is not None:
                self.logger.log("mcp_call", agent=self.agent_name, role=self.role, tool=tool,
                                path=path, ok=error is None, error=error)

    async def read(self, path: str) -> str:
        """Read one UTF-8 artifact, preserving empty text, Unicode, and newlines."""
        return await self._call("read_artifact", path, {"path": path}, str)

    async def read_optional(self, path: str) -> str | None:
        """Return None only for a server-confirmed missing artifact."""
        try:
            return await self.read(path)
        except HandoffError as exc:
            if exc.detail.startswith("NOT_FOUND:"):
                return None
            raise

    async def write(self, path: str, content: str) -> None:
        """Publish one artifact and verify the server acknowledged this write."""
        def acknowledge(payload: str) -> None:
            """Require confirmation of the requested path and encoded byte count."""
            expected = {"ok": True, "path": path, "bytes": len(content.encode("utf-8"))}
            if json.loads(payload) != expected:
                raise ValueError("MCP server did not acknowledge the artifact write")

        await self._call("write_artifact", path, {"path": path, "content": content}, acknowledge)

    async def list(self, prefix: str = "") -> list[str]:
        """Return the server's sorted, run-relative paths with the requested prefix."""
        def decode_paths(payload: str) -> list[str]:
            """Check the tool's JSON list before passing paths to the next agent."""
            paths = json.loads(payload)
            if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
                raise ValueError("MCP server returned an invalid artifact list")
            return paths

        return await self._call("list_artifacts", prefix, {"prefix": prefix}, decode_paths)

    async def read_many(self, paths: Iterable[str]) -> dict[str, str]:
        """Read the requested paths through this session, preserving input order."""
        return {path: await self.read(path) for path in paths}
