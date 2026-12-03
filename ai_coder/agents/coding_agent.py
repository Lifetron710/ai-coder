# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/agents/coding_agent.py — Implement assigned tasks and fix APP_BUG reports via MCP.
"""Coding worker agent that produces and repairs owned project files through MCP."""

from __future__ import annotations

import json
from typing import Any, ClassVar

from ai_coder.agents.base import BaseAgent
from ai_coder.agents.prompts import (
    CODING_FIX_SYSTEM,
    CODING_SYSTEM,
    build_coding_fix_prompt,
    build_coding_task_prompt,
)


def _validate_files_envelope(payload: Any) -> list[str]:
    """Check that a coding response is a JSON object with a well-formed 'files' list."""
    if not isinstance(payload, dict):
        return ["Response must be a JSON object with a 'files' list."]
    files = payload.get("files")
    if not isinstance(files, list):
        return ["Response must include 'files' as a list of {path, content} objects."]
    errors: list[str] = []
    for idx, entry in enumerate(files):
        if not isinstance(entry, dict):
            errors.append(f"files[{idx}] must be an object with 'path' and 'content'.")
            continue
        path = entry.get("path")
        content = entry.get("content")
        if not isinstance(path, str) or not path.strip():
            errors.append(f"files[{idx}].path must be a non-empty string.")
        if not isinstance(content, str) or not content.strip():
            errors.append(f"files[{idx}].content for {path!r} must be a non-empty string.")
    return errors


def _validate_fix_envelope(payload: Any) -> list[str]:
    """Check that a fix response includes valid 'files', optional 'disputes', and 'notes'."""
    errors = _validate_files_envelope(payload)
    if not isinstance(payload, dict):
        return errors
    disputes = payload.get("disputes", [])
    if not isinstance(disputes, list) or not all(isinstance(d, dict) for d in disputes):
        errors.append("'disputes' must be a list of objects.")
    return errors


def _normalize_rel_path(path: str) -> str:
    """Strip optional leading './' or 'project/' prefixes for consistent ownership matching."""
    cleaned = path.strip()
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned.startswith("project/"):
        cleaned = cleaned[len("project/"):]
    return cleaned


def _check_python_syntax(files_map: dict[str, str]) -> dict[str, str]:
    """Compile every .py file in files_map and return a mapping of path -> error message."""
    syntax_errors: dict[str, str] = {}
    for rel_path, content in files_map.items():
        if rel_path.endswith(".py"):
            try:
                compile(content, rel_path, "exec")
            except SyntaxError as exc:
                syntax_errors[rel_path] = f"Line {exc.lineno}: {exc.msg}"
    return syntax_errors


def _requirements_text(plan: dict) -> str:
    """Write one installable name per dependency from the validated plan."""
    return "".join(f"{name}\n" for name in dict.fromkeys([*plan.get("dependencies", []), "pytest"]))


class CodingAgent(BaseAgent):
    """Parallel coding worker that owns a subset of project files per task or fix item."""

    role: ClassVar[str] = "coding"

    async def _read_existing_project_files(self, project_rel_paths: list[str]) -> dict[str, str]:
        """Read whichever requested project-relative files already exist via MCP read_many.

        Using list() before read_many() avoids NOT_FOUND errors while preserving
        batch reads for all available files.
        """
        if not project_rel_paths:
            return {}
        existing = set(await self.artifacts.list("project/"))
        mcp_to_rel: dict[str, str] = {}
        present_mcp: list[str] = []
        for rel in dict.fromkeys(project_rel_paths):
            mcp_path = self.project_path(rel)
            if mcp_path in existing:
                mcp_to_rel[mcp_path] = rel
                present_mcp.append(mcp_path)
        if not present_mcp:
            return {}
        raw = await self.artifacts.read_many(present_mcp)
        return {mcp_to_rel[mcp_path]: content for mcp_path, content in raw.items()}

    def _extract_owned_files(
        self,
        payload: dict[str, Any],
        allowed: set[str],
        scope_id: str,
    ) -> dict[str, str]:
        """Filter model-returned files to those in allowed, logging any rejected paths."""
        accepted: dict[str, str] = {}
        for entry in payload.get("files", []):
            raw_path = entry["path"]
            rel_path = _normalize_rel_path(raw_path)
            content = entry["content"]
            if rel_path not in allowed:
                self.log_event(
                    "coding_rejected_out_of_scope_file",
                    scope_id=scope_id,
                    path=raw_path,
                )
                continue
            accepted[rel_path] = content
        return accepted

    async def _repair_syntax(
        self,
        system_instruction: str,
        base_prompt: str,
        files_map: dict[str, str],
        allowed: set[str],
        scope_id: str,
    ) -> dict[str, str]:
        """Run one targeted repair call when any returned Python file fails compile()."""
        syntax_errors = _check_python_syntax(files_map)
        if not syntax_errors:
            return files_map

        self.log_event("coding_syntax_repair_start", scope_id=scope_id, errors=syntax_errors)
        broken_list = "\n".join(f"- {p}: {msg}" for p, msg in syntax_errors.items())
        broken_sources = "\n\n".join(
            f"--- BROKEN FILE: {p} ---\n{files_map[p]}" for p in syntax_errors
        )
        repair_prompt = (
            f"{base_prompt}\n\n"
            "The following Python files you returned failed `compile()` with syntax errors:\n"
            f"{broken_list}\n\n"
            f"{broken_sources}\n\n"
            "Return ONLY valid JSON with the corrected full contents of the broken files."
        )
        repaired_payload = await self.ask_json(
            system_instruction,
            repair_prompt,
            validator=_validate_files_envelope,
        )
        repaired = self._extract_owned_files(repaired_payload, allowed, scope_id)
        merged = {**files_map, **repaired}
        remaining = _check_python_syntax(merged)
        if remaining:
            summary = "; ".join(f"{p} ({msg})" for p, msg in remaining.items())
            raise ValueError(f"Syntax error persists after repair for {scope_id}: {summary}")
        return merged

    async def implement_task(self, plan: dict, task: dict) -> list[str]:
        """Implement all files owned by a build-plan task and publish them via MCP.

        Args:
            plan: Parsed build_plan.json dictionary.
            task: Assigned task dictionary from plan['tasks'].

        Returns:
            List of project-relative POSIX file paths written via MCP.

        Raises:
            ValueError: If owned files remain missing or fail Python compilation after repair.
        """
        task_id = str(task.get("id", "T?"))
        owned_order = list(dict.fromkeys(task.get("files") or []))
        allowed = set(owned_order)
        self.log_event("coding_task_start", task_id=task_id, files=owned_order)

        # Read brief and build_plan.json over MCP so the audit log records the handoff.
        brief = await self.read("brief.md")
        await self.read("build_plan.json")

        # Gather dependency tasks' files (tolerating any missing files).
        tasks_by_id = {
            t["id"]: t for t in (plan.get("tasks") or []) if isinstance(t, dict) and "id" in t
        }
        dep_rel_paths: list[str] = []
        for dep_id in task.get("depends_on") or []:
            dep_task = tasks_by_id.get(dep_id)
            if dep_task:
                dep_rel_paths.extend(dep_task.get("files") or [])
        dep_files = await self._read_existing_project_files(dep_rel_paths)

        prompt = build_coding_task_prompt(
            run_id=self.run_id,
            agent_name=self.name,
            brief=brief,
            plan=plan,
            task=task,
            dep_files=dep_files,
        )

        accepted: dict[str, str] = {}
        if allowed - {"requirements.txt"}:
            payload = await self.ask_json(CODING_SYSTEM, prompt, validator=_validate_files_envelope)
            accepted = self._extract_owned_files(payload, allowed, task_id)
            accepted = await self._repair_syntax(CODING_SYSTEM, prompt, accepted, allowed, task_id)
        if "requirements.txt" in allowed:
            accepted["requirements.txt"] = _requirements_text(plan)

        # If any owned files were omitted, run one focused follow-up asking only for them.
        missing = [p for p in owned_order if p not in accepted]
        if missing:
            self.log_event("coding_missing_files_followup", task_id=task_id, missing=missing)
            followup_prompt = (
                f"{prompt}\n\n"
                f"You omitted the following required owned files for task {task_id}: "
                f"{json.dumps(missing)}.\n"
                "Return ONLY valid JSON containing the complete contents of those missing files."
            )
            followup_payload = await self.ask_json(
                CODING_SYSTEM,
                followup_prompt,
                validator=_validate_files_envelope,
            )
            followup_files = self._extract_owned_files(followup_payload, set(missing), task_id)
            followup_files = await self._repair_syntax(
                CODING_SYSTEM,
                followup_prompt,
                followup_files,
                set(missing),
                task_id,
            )
            accepted.update(followup_files)

        still_missing = [p for p in owned_order if p not in accepted]
        if still_missing:
            raise ValueError(
                f"Task {task_id} did not produce all owned files: {', '.join(still_missing)}"
            )

        written: list[str] = []
        for rel_path in owned_order:
            await self.write(self.project_path(rel_path), accepted[rel_path])
            written.append(rel_path)

        self.log_event("coding_task_done", task_id=task_id, files=written)
        return written

    async def fix(self, plan: dict, work_item: dict) -> dict:
        """Fix integration errors or APP_BUG reports within the work item's allowed files.

        Args:
            plan: Parsed build_plan.json dictionary.
            work_item: Dict containing id, kind ('integration'|'app_bug'), files,
                reports, error_output, and context_files.

        Returns:
            Dictionary with keys 'changed_files', 'disputes', and 'notes'.

        Raises:
            ValueError: If any modified Python file fails compilation after one repair round.
        """
        item_id = str(work_item.get("id", "fix"))
        allowed_order = list(dict.fromkeys(work_item.get("files") or []))
        allowed = set(allowed_order)
        context_paths = [
            p for p in (work_item.get("context_files") or []) if p not in allowed
        ]
        self.log_event("coding_fix_start", work_item_id=item_id, files=allowed_order)

        brief = await self.read("brief.md")
        allowed_contents = await self._read_existing_project_files(allowed_order)
        context_contents = await self._read_existing_project_files(context_paths)

        prompt = build_coding_fix_prompt(
            run_id=self.run_id,
            agent_name=self.name,
            brief=brief,
            plan=plan,
            work_item=work_item,
            allowed_contents=allowed_contents,
            context_contents=context_contents,
        )

        payload = await self.ask_json(CODING_FIX_SYSTEM, prompt, validator=_validate_fix_envelope)
        accepted = self._extract_owned_files(payload, allowed, item_id)
        accepted = await self._repair_syntax(CODING_FIX_SYSTEM, prompt, accepted, allowed, item_id)
        if "requirements.txt" in accepted or ("requirements.txt" in allowed and "requirements.txt" not in allowed_contents):
            accepted["requirements.txt"] = _requirements_text(plan)

        changed_files: list[str] = []
        for rel_path in allowed_order:
            if rel_path in accepted:
                await self.write(self.project_path(rel_path), accepted[rel_path])
                changed_files.append(rel_path)

        disputes = payload.get("disputes") if isinstance(payload.get("disputes"), list) else []
        notes = str(payload.get("notes") or "")
        self.log_event(
            "coding_fix_done",
            work_item_id=item_id,
            changed_files=changed_files,
            dispute_count=len(disputes),
        )
        return {
            "changed_files": changed_files,
            "disputes": disputes,
            "notes": notes,
        }
