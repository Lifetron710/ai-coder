# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/agents/base.py — Shared base class for MCP-backed LLM agents.
"""Common agent plumbing for instrumented JSON generation, MCP I/O, and run logging."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

from ai_coder.config import Settings
from ai_coder.llm_client import InstrumentedLLMClient
from ai_coder.mcp_client import ArtifactClient
from ai_coder.run_store import RunLogger


class BaseAgent:
    """Base collaborator wrapper shared by orchestrator, coding, and testing agents."""

    role: ClassVar[str] = ""

    def __init__(
        self,
        name: str,
        llm: InstrumentedLLMClient,
        artifacts: ArtifactClient,
        settings: Settings,
        logger: RunLogger,
        run_id: str,
    ) -> None:
        """Bind an agent instance to its shared LLM client and private MCP client.

        Args:
            name: Logical agent or worker name (e.g. 'orchestrator_agent', 'coding_agent_1').
            llm: Shared instrumented DeepSeek client that accounts for every request.
            artifacts: Role-bound MCP ArtifactClient owned by this agent's asyncio task.
            settings: Immutable run configuration.
            logger: Structured JSONL logger for the current run.
            run_id: Unique identifier of the active run.
        """
        self.name = name
        self.llm = llm
        self.artifacts = artifacts
        self.settings = settings
        self.logger = logger
        self.run_id = run_id

    @staticmethod
    def project_path(rel: str) -> str:
        """Convert a project-relative POSIX path to a run-relative MCP artifact path.

        Args:
            rel: Project-relative path such as 'daily_digest/core.py'.

        Returns:
            Run-relative path prefixed with 'project/'.
        """
        cleaned = rel[2:] if rel.startswith("./") else rel
        return f"project/{cleaned}"

    def log_event(self, event: str, **fields: Any) -> None:
        """Record an agent-scoped structured event in the run log.

        Args:
            event: Short event name (e.g. 'orchestrator_started', 'coding_task_done').
            **fields: Additional JSON-serializable event fields.
        """
        if self.logger is not None:
            self.logger.log(event, agent=self.name, role=self.role, **fields)

    async def ask_json(
        self,
        system_instruction: str,
        prompt: str,
        validator: Callable[[Any], list[str]] | None = None,
    ) -> Any:
        """Request validated JSON from the shared LLM client and return the parsed payload.

        Args:
            system_instruction: System prompt defining the agent's role and schema.
            prompt: Task-specific user prompt.
            validator: Optional callable returning a list of validation error strings.

        Returns:
            Parsed JSON object or array that passed validation.
        """
        self.log_event("agent_ask_json_start", has_validator=validator is not None)
        value, result = await self.llm.generate_json(
            agent=self.name,
            system_instruction=system_instruction,
            prompt=prompt,
            validator=validator,
        )
        self.log_event(
            "agent_ask_json_done",
            call_id=result.call_id,
            key_label=result.key_label,
            attempts=result.attempts,
            total_tokens=result.total_tokens,
        )
        return value

    async def read(self, path: str) -> str:
        """Read a required run-relative artifact through the agent's MCP client.

        Args:
            path: Run-relative POSIX path (e.g. 'brief.md' or 'project/pkg/core.py').

        Returns:
            UTF-8 text contents of the artifact.
        """
        return await self.artifacts.read(path)

    async def read_optional(self, path: str) -> str | None:
        """Read a run-relative artifact through MCP, returning None if it does not exist.

        Args:
            path: Run-relative POSIX path.

        Returns:
            Artifact text, or None when the MCP server reports NOT_FOUND.
        """
        return await self.artifacts.read_optional(path)

    async def write(self, path: str, content: str) -> None:
        """Publish a run-relative artifact through the agent's MCP client.

        Args:
            path: Run-relative POSIX path permitted for this agent's role.
            content: Full UTF-8 text to write.
        """
        await self.artifacts.write(path, content)
        self.log_event("agent_artifact_written", path=path, bytes=len(content.encode("utf-8")))
