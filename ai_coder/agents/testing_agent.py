# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/agents/testing_agent.py — Write requirement-driven suites and triage failures.
"""Testing agent that writes pytest suites and classifies failures with evidence over MCP."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, ClassVar

from ai_coder.agents.base import BaseAgent
from ai_coder.agents.testing_prompts import TEST_WRITER_SYSTEM, TRIAGE_SYSTEM
from ai_coder.code_inspect import audit_test_source, local_test_modules
from ai_coder.events import StageError
from ai_coder.llm_client import LLMError
from ai_coder.mcp_client import HandoffError
from ai_coder.run_store import validate_relative_path
from ai_coder.runner import TestSummary


def _normalize(path: str) -> str:
    """Strip a leading './' so project-relative paths stay unambiguous on disk."""
    return path[2:] if path.startswith("./") else path


def _test_file_errors(files: Any, *, check_compile: bool) -> list[str]:
    """Check each proposed write before MCP, deferring triage compilation to its per-file audit."""
    if not isinstance(files, list):
        return ["Expected a list of files with string 'path' and 'content'."]
    problems: list[str] = []
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) for key in ("path", "content")
        ):
            problems.append("Each file entry needs string 'path' and 'content'.")
            continue
        path = _normalize(item["path"])
        try:
            validate_relative_path(path)
        except ValueError:
            problems.append(f"Invalid file path: {path!r}")
            continue
        if not path.startswith("tests/"):
            problems.append(f"Test files must live under tests/: {path!r}")
        elif not path.endswith(".py") and not path.startswith("tests/fixtures/"):
            problems.append(f"Test fixture data must live under tests/fixtures/: {path!r}")
        key = path.casefold()
        if key in seen:
            problems.append(f"Duplicate file entry: {path!r}")
        seen.add(key)
        if check_compile and path.endswith(".py"):
            try:
                compile(item["content"], path, "exec", dont_inherit=True)
            except (ValueError, SyntaxError) as exc:
                problems.append(f"{path}: does not compile: {exc}")
    return problems


class TestingAgent(BaseAgent):
    """Write requirement-driven pytest suites, extend them, and triage their failures."""

    role: ClassVar[str] = "testing"

    # ------------------------------------------------------------------ suite writing

    def _suite_validator(self, reply: Any) -> list[str]:
        """Reject payloads whose files are unsafe, missing tests/, or not valid Python.

        Python files must compile so pytest can collect them. Fixtures retain their native format.
        """
        if not isinstance(reply, dict):
            return ["Expected a JSON object with 'files' and 'test_plan'."]
        files = reply.get("files")
        problems = _test_file_errors(files, check_compile=True)
        if files == []:
            problems.append("'files' must contain at least one file.")
        test_plan = reply.get("test_plan")
        if not isinstance(test_plan, list):
            return [*problems, "'test_plan' must be a list."]
        for entry in test_plan:
            if (not isinstance(entry, dict)
                    or not all(isinstance(entry.get(key), str) and entry.get(key)
                               for key in ("test_id", "derivation"))
                    or not isinstance(entry.get("req_ids"), list)):
                problems.append("Each test_plan entry needs test_id, req_ids and derivation.")
        return problems

    def _target_count(self, plan: dict) -> int:
        """Read the plan's suite target, falling back to the configured default."""
        strategy = plan.get("test_strategy")
        count = strategy.get("target_count", 0) if isinstance(strategy, dict) else 0
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            return count
        return self.settings.target_tests

    async def _generate_suite(self, plan: dict, implemented: list[dict], *,
                              current: int | None = None, needed: int = 0,
                              problems: list[dict] | None = None) -> list[str]:
        """Generate and publish one validated initial or extended suite through MCP."""
        operation = "write_suite" if current is None else "extend_suite"
        self.log_event(f"testing_{operation}_start", current=current, needed=needed)
        try:
            prompt = await self._suite_prompt(plan, implemented, current, needed, problems)
            reply = await self.ask_json(TEST_WRITER_SYSTEM, prompt, validator=self._suite_validator)
            written = await self._apply_files(reply)
        except (LLMError, HandoffError) as exc:
            raise StageError("testing", f"Test suite generation failed: {exc}", cause=exc) from exc
        self.log_event(f"testing_{operation}_done", files=len(written), plan_entries=len(reply["test_plan"]))
        return written

    async def _suite_prompt(self, plan: dict, implemented: list[dict], current: int | None,
                            needed: int, problems: list[dict] | None) -> str:
        """Assemble the evidence a test writer needs: requirements, plan, and real code."""
        sections: list[str] = []
        brief = await self.read("brief.md")
        sections.append(f"=== BRIEF ===\n{brief}")
        plan_source = await self.read("build_plan.json")
        sections.append(f"=== BUILD PLAN ===\n{plan_source}")
        sections.append(f"=== IMPLEMENTED INTERFACE ===\n{json.dumps(implemented, indent=2)}")
        target = self._target_count(plan)
        minimum = self.settings.min_tests
        if current is not None:
            sections.append(
                f"=== TASK ===\nExtend the existing suite: at least {needed} more tests are "
                f"required (currently {current} collected, minimum {minimum}, target {target}). "
                "Preserve every existing valid test and its requirements."
            )
            if problems:
                sections.append(
                    "=== AUDIT FINDINGS ===\n" + json.dumps(problems, indent=2)
                    + "\nFix every listed finding without weakening any assertion."
                )
            test_paths = await self.artifacts.list("project/tests/")
            current_tests = await self.artifacts.read_many(test_paths)
            if current_tests:
                rendered = "\n".join(f"--- {path} ---\n{content}"
                                     for path, content in current_tests.items())
                sections.append(f"=== CURRENT TESTS ===\n{rendered}")
            existing_plan = await self.read_optional("reports/test_plan.json")
            if existing_plan:
                sections.append(f"=== CURRENT TEST PLAN ===\n{existing_plan}")
        else:
            sections.append(
                f"=== TASK ===\nWrite the initial pytest suite for the project described "
                f"above: {target} independent, deterministic tests (at least {minimum}). "
                "Follow every rule in your system instructions and return ONLY the required JSON."
            )
        sources = await self._project_sources()
        if sources:
            rendered = "\n".join(f"--- {path} ---\n{content}"
                                 for path, content in sources.items())
            sections.append(f"=== APPLICATION SOURCE ===\n{rendered}")
        sections.append(f"REQUIRED PYTHON HEADER: # Generated by SWE 119 AI Coder "
                        f"(run {self.run_id}, task testing, {self.name})")
        return "\n\n".join(sections)

    async def _project_sources(self) -> dict[str, str]:
        """Read every project artifact except the tests so writers see the real code."""
        paths = await self.artifacts.list("project/")
        app_paths = [path for path in paths if not path.startswith("project/tests/")]
        return await self.artifacts.read_many(app_paths)

    async def _apply_files(self, reply: dict) -> list[str]:
        """Publish generated test files and merge their traceability into the shared plan."""
        written: list[str] = []
        for item in reply.get("files", []):
            path = _normalize(item["path"])
            await self.write(self.project_path(path), item["content"])
            written.append(path)
        previous = await self.read_optional("reports/test_plan.json")
        try:
            merged = json.loads(previous) if previous else {}
        except json.JSONDecodeError:
            merged = {}
        entries = merged.get("test_plan", []) if isinstance(merged, dict) else []
        by_id = {entry.get("test_id"): entry for entry in entries if isinstance(entry, dict)}
        for entry in reply.get("test_plan", []):
            by_id[entry.get("test_id")] = entry
        payload = json.dumps({"test_plan": list(by_id.values())},
                             ensure_ascii=False, indent=2) + "\n"
        await self.write("reports/test_plan.json", payload)
        return written

    async def write_suite(self, plan: dict, implemented: list[dict]) -> list[str]:
        """Write the initial requirement-driven suite, with one repair round on bad output.

        Args:
            plan: Validated build plan with requirements, package and test strategy.
            implemented: Public interface extracted from the current application source.

        Returns:
            Project-relative paths written through MCP.

        Raises:
            StageError: If the model output stays invalid after repair or an MCP
                handoff fails.
        """
        return await self._generate_suite(plan, implemented)

    async def extend_suite(self, plan: dict, implemented: list[dict], current: int,
                           needed: int, problems: list[dict]) -> list[str]:
        """Add tests until the minimum count is met and repair audit findings.

        Args:
            plan: Validated build plan.
            implemented: Public interface extracted from the current application source.
            current: Number of tests pytest collected for the current suite.
            needed: Additional tests required to reach the minimum.
            problems: audit_tests findings that must be repaired.

        Returns:
            Project-relative paths written through MCP.

        Raises:
            StageError: If the model output stays invalid after repair or an MCP
                handoff fails.
        """
        return await self._generate_suite(plan, implemented, current=current, needed=needed, problems=problems)

    # ----------------------------------------------------------------------- triage

    def _triage_validator(self, failures: list[dict]) -> Callable[[Any], list[str]]:
        """Require exactly one valid verdict per failure and test-only file updates."""
        expected = {failure["test_id"] for failure in failures}

        def validate(reply: Any) -> list[str]:
            """Return repair instructions for malformed verdicts and out-of-scope updates."""
            problems: list[str] = []
            if not isinstance(reply, dict):
                return ["Expected a JSON object with 'verdicts' and 'test_file_updates'."]
            verdicts = reply.get("verdicts")
            if not isinstance(verdicts, list):
                return ["'verdicts' must be a list with one entry per failing test."]
            seen: set[str] = set()
            for verdict in verdicts:
                if not isinstance(verdict, dict):
                    problems.append("Each verdict must be an object.")
                    continue
                test_id = verdict.get("test_id")
                if not isinstance(test_id, str) or not test_id:
                    problems.append("Each verdict needs a string test_id.")
                    continue
                if test_id in seen:
                    problems.append(f"Duplicate verdict for {test_id!r}.")
                seen.add(test_id)
                classification = verdict.get("classification")
                if classification not in ("APP_BUG", "TEST_BUG", "ENVIRONMENT", "AMBIGUOUS"):
                    problems.append(f"Invalid classification for {test_id!r}: {classification!r}")
                confidence = verdict.get("confidence")
                if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
                        or not 0 <= confidence <= 1):
                    problems.append(f"confidence for {test_id!r} must be a number between 0 and 1.")
                if classification == "APP_BUG":
                    target = verdict.get("target_file")
                    if not isinstance(target, str) or not target:
                        problems.append(f"APP_BUG verdict for {test_id!r} needs a target_file.")
                    else:
                        target = _normalize(target)
                        try:
                            validate_relative_path(target)
                        except ValueError:
                            problems.append(f"APP_BUG target_file is not a valid project path: {target!r}")
                        if target.casefold().split("/", 1)[0] == "tests":
                            problems.append(f"APP_BUG target_file must be application code, "
                                            f"not a test: {target!r}")
            if seen != expected:
                problems.append("Verdict test_ids must match the failing tests exactly: "
                                f"expected {sorted(expected)}, got {sorted(seen)}.")
            problems.extend(_test_file_errors(reply.get("test_file_updates"), check_compile=False))
            return problems

        return validate

    def _traceback_paths(self, tracebacks: list[str], paths: set[str]) -> set[str]:
        """Match Python and pytest traceback frames to files in this project's MCP listing."""
        root = (self.artifacts.run_dir / "project").resolve()
        selected: set[str] = set()
        for text in tracebacks:
            frames = re.findall(r"""File ["']([^"'\n]+\.py)["']""", text)
            frames.extend(re.findall(r"^\s*([^\r\n]+?\.py):\d+\b", text, re.MULTILINE))
            for raw in frames:
                path = Path(raw.replace("\\", "/"))
                if path.is_absolute():
                    if not path.is_relative_to(root):
                        continue
                    path = path.relative_to(root)
                artifact = self.project_path(path.as_posix())
                if artifact in paths and not artifact.startswith("project/tests/"):
                    selected.add(artifact)
        return selected

    async def _triage_prompt(self, plan: dict, implemented: list[dict], summary: TestSummary,
                             history: list[dict], disputes: list[dict]) -> str:
        """Assemble failures, their test and application sources, history and disputes."""
        sections: list[str] = []
        brief = await self.read("brief.md")
        sections.append(f"=== BRIEF ===\n{brief}")
        failures = summary.failures
        sections.append("=== FAILURES ===\n" + json.dumps([{
            "test_id": failure["test_id"], "kind": failure.get("kind", ""),
            "message": failure.get("message", ""), "traceback": failure.get("traceback", "")[:4096],
        } for failure in failures], indent=2))
        available = set(await self.artifacts.list("project/"))
        test_files = {self.project_path(failure["test_id"].partition("::")[0])
                      for failure in failures}
        fixture_files = {path for path in available if path.startswith(
            ("project/tests/fixtures/", "project/fixtures/")) or path == "project/tests/conftest.py"}
        app_files = self._traceback_paths([f.get("traceback", "") for f in failures], available)
        for title, selected in (
            ("FAILING TEST FILES", test_files & available),
            ("APPLICATION SOURCE (FROM TRACEBACKS)", app_files),
            ("FIXTURE DATA", fixture_files),
        ):
            if not selected:
                continue
            sources = await self.artifacts.read_many(sorted(selected))
            rendered = "\n".join(f"--- {path} ---\n{content}"
                                 for path, content in sources.items())
            sections.append(f"=== {title} ===\n{rendered}")
        sections.append(f"=== IMPLEMENTED INTERFACE ===\n{json.dumps(implemented, indent=2)}")
        plan_source = await self.read("build_plan.json")
        sections.append(f"=== BUILD PLAN ===\n{plan_source}")
        failing_ids = {failure["test_id"] for failure in failures}
        prior = [verdict for verdict in history if verdict.get("test_id") in failing_ids]
        if prior:
            sections.append("=== PRIOR VERDICTS FOR THESE TESTS ===\n" + json.dumps(prior, indent=2))
        if disputes:
            sections.append("=== DISPUTES ===\n" + json.dumps(disputes, indent=2))
        sections.append(
            "=== TASK ===\nClassify every failing test exactly once, following the ordered "
            "source-of-truth procedure in your system instructions. Return ONLY the required JSON."
        )
        return "\n\n".join(sections)

    async def _apply_updates(self, updates: list[dict], plan: dict) -> tuple[list[dict], list[dict]]:
        """Write corrected test files only when they compile and survive the source audit."""
        packages = {plan["package"]} if plan.get("package") else set()
        dependencies = plan.get("dependencies", [])
        applied: list[dict] = []
        rejected: list[dict] = []
        paths = await self.artifacts.list("project/tests/")
        local_modules = local_test_modules([path.removeprefix("project/") for path in paths])
        for update in updates:
            path = _normalize(update["path"])
            content = update["content"]
            problems = (audit_test_source(path, content, packages, dependencies=dependencies,
                                          local_modules=local_modules)
                        if path.endswith(".py") else [])
            if problems:
                rejected.append({"path": path, "problems": problems})
                self.log_event("testing_update_rejected", path=path, problems=problems)
                continue
            await self.write(self.project_path(path), content)
            applied.append({"path": path})
            self.log_event("testing_update_applied", path=path)
        return applied, rejected

    async def triage(self, plan: dict, implemented: list[dict], summary: TestSummary,
                     attempt: int, history: list[dict], disputes: list[dict]) -> dict:
        """Classify each failure from evidence and apply only test edits that survive audit.

        Args:
            plan: Validated build plan (source of truth alongside brief.md).
            implemented: Public interface extracted from the current application source.
            summary: TestSummary of the measured attempt whose failures need triage.
            attempt: One-based retry number; the report is saved as triage_attempt_<n>.json.
            history: Prior verdicts, used to detect repeated classifications.
            disputes: Coding-agent disputes carrying requirement evidence.

        Returns:
            The persisted report: verdicts (with low-confidence APP_BUG claims demoted
            to AMBIGUOUS), applied and rejected test file updates, and the model summary.

        Raises:
            StageError: If the model output stays invalid after repair or an MCP
                handoff fails.
        """
        self.log_event("testing_triage_start", attempt=attempt)
        try:
            prompt = await self._triage_prompt(plan, implemented, summary, history, disputes)
            reply = await self.ask_json(
                TRIAGE_SYSTEM, prompt,
                validator=self._triage_validator(summary.failures),
            )
            # Rule above schema: an APP_BUG claim with confidence < 0.6 is an ambiguity.
            verdicts = reply.get("verdicts", [])
            for verdict in verdicts:
                if verdict["classification"] == "APP_BUG" and verdict["confidence"] < 0.6:
                    verdict["classification"] = "AMBIGUOUS"
            applied, rejected = await self._apply_updates(reply.get("test_file_updates", []), plan)
            report = {
                **reply,
                "applied_updates": applied,
                "rejected_updates": rejected,
            }
            payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            await self.write(f"reports/triage_attempt_{attempt}.json", payload)
        except (LLMError, HandoffError) as exc:
            raise StageError("testing", f"Failure triage failed: {exc}", cause=exc) from exc
        self.log_event("testing_triage_done", attempt=attempt, applied=len(applied),
                       rejected=len(rejected),
                       classifications=[v.get("classification") for v in verdicts])
        return report
