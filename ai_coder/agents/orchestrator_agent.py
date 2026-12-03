# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/agents/orchestrator_agent.py — Plan requirements and dynamic task DAG via MCP.
"""Orchestrator agent that transforms brief.md into validated build_plan.json and build_plan.md."""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar

from ai_coder.agents.base import BaseAgent
from ai_coder.agents.prompts import ORCHESTRATOR_SYSTEM, build_orchestrator_prompt
from ai_coder.events import StageError
from ai_coder.llm_client import InvalidModelOutput, LLMError
from ai_coder.mcp_client import HandoffError
from ai_coder.plan_schema import PROJECT_TEST_SCRIPT, file_owner, render_build_plan_md, validate_build_plan


class OrchestratorAgent(BaseAgent):
    """Read the user's requirement brief and publish a validated build plan for coding workers."""

    role: ClassVar[str] = "orchestrator"

    def _normalize_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Enforce minimum target test count and pytest dependency on a validated plan.

        Args:
            plan: Build plan dictionary that passed validate_build_plan.

        Returns:
            Normalized build plan dictionary.
        """
        strategy = plan.setdefault("test_strategy", {})
        if isinstance(strategy, dict):
            current = strategy.get("target_count", 0)
            current_int = current if isinstance(current, int) and not isinstance(current, bool) else 0
            strategy["target_count"] = max(self.settings.target_tests, current_int)

        deps = plan.setdefault("dependencies", [])
        if isinstance(deps, list) and "pytest" not in deps:
            deps.append("pytest")

        return plan

    async def plan(self) -> dict:
        """Read brief.md over MCP, generate and validate build_plan.json, and publish both formats.

        Returns:
            Normalized build plan dictionary written to build_plan.json.

        Raises:
            StageError: If brief.md is invalid/too long, LLM planning fails after repair,
                or an MCP handoff error occurs.
        """
        self.log_event("orchestrator_plan_start")
        try:
            brief = await self.read("brief.md")
        except HandoffError as exc:
            raise StageError("orchestrator", f"Failed to read brief.md via MCP: {exc}", cause=exc) from exc

        if not brief or not brief.strip():
            raise StageError("orchestrator", "Submitted brief.md is empty.")
        if len(brief) > self.settings.max_brief_chars:
            raise StageError(
                "orchestrator",
                f"Submitted brief ({len(brief)} chars) exceeds max_brief_chars "
                f"({self.settings.max_brief_chars}).",
            )

        prompt = build_orchestrator_prompt(brief)
        requires_project_tests = re.search(
            rf"(?<![\w./\\-]){re.escape(PROJECT_TEST_SCRIPT)}(?![\w./\\-])", brief
        ) is not None

        def validate(plan: Any) -> list[str]:
            """Require the brief's project-level test command to have a coding task owner."""
            errors = validate_build_plan(plan)
            if not errors and requires_project_tests and not file_owner(plan, PROJECT_TEST_SCRIPT):
                errors.append(f"Assign {PROJECT_TEST_SCRIPT} to a coding task as required by the brief.")
            return errors

        # First call uses generate_json's built-in 1-round repair; if still invalid,
        # run one additional explicit repair request listing the validator errors.
        try:
            plan_obj = await self.ask_json(
                ORCHESTRATOR_SYSTEM,
                prompt,
                validator=validate,
            )
        except LLMError as first_err:
            if not isinstance(first_err, InvalidModelOutput):
                raise StageError(
                    "orchestrator",
                    f"Orchestrator failed: {first_err.detail}",
                    cause=first_err,
                ) from first_err
            self.log_event("orchestrator_explicit_repair", prior_error=first_err.detail)
            repair_prompt = (
                f"{prompt}\n\n"
                "The previous build plan failed schema validation with these errors:\n"
                f"{first_err.detail}\n\n"
                "Fix EVERY listed error and return ONLY the corrected `build_plan.json` object."
            )
            try:
                plan_obj, repair_res = await self.llm.generate_json(
                    agent=self.name,
                    system_instruction=ORCHESTRATOR_SYSTEM,
                    prompt=repair_prompt,
                    validator=validate,
                    max_repairs=0,
                )
                self.log_event(
                    "orchestrator_explicit_repair_done",
                    call_id=repair_res.call_id,
                    key_label=repair_res.key_label,
                    total_tokens=repair_res.total_tokens,
                )
            except LLMError as exc:
                raise StageError(
                    "orchestrator",
                    f"Orchestrator could not produce a valid build plan after repair: {exc.detail}",
                    cause=exc,
                ) from exc

        plan_obj = self._normalize_plan(plan_obj)
        post_errors = validate(plan_obj)
        if post_errors:
            raise StageError(
                "orchestrator",
                "Normalized build plan failed validation: " + "; ".join(post_errors),
            )

        plan_json = json.dumps(plan_obj, ensure_ascii=False, indent=2) + "\n"
        plan_md = render_build_plan_md(plan_obj)

        try:
            await self.write("build_plan.json", plan_json)
            await self.write("build_plan.md", plan_md)
        except HandoffError as exc:
            raise StageError(
                "orchestrator",
                f"Failed to publish build plan artifacts via MCP: {exc}",
                cause=exc,
            ) from exc

        self.log_event(
            "orchestrator_plan_done",
            package=plan_obj.get("package"),
            task_count=len(plan_obj.get("tasks") or []),
            req_count=len(plan_obj.get("requirements") or []),
        )
        return plan_obj
