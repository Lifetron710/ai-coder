# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/agents/testing_agent.py — Generate, audit, extend, and triage pytest suites via MCP.
"""Testing agent that writes pytest suites and triages APP_BUG vs TEST_BUG failures over MCP."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any, ClassVar

from ai_coder.agents.base import BaseAgent
from ai_coder.agents.testing_prompts import (
    TEST_EXTENDER_SYSTEM,
    TEST_WRITER_SYSTEM,
    TRIAGE_SYSTEM,
    build_extend_suite_prompt,
    build_triage_prompt,
    build_write_suite_prompt,
)
from ai_coder.code_inspect import audit_tests, interface_drift
from ai_coder.run_store import validate_relative_path
from ai_coder.runner import TestSummary

_VALID_CLASSIFICATIONS = frozenset({"APP_BUG", "TEST_BUG", "ENVIRONMENT", "AMBIGUOUS"})
_TRACEBACK_FILE_RE = re.compile(r'File "([^"]+\.py)"')


def _normalize_project_rel(raw_path: str) -> str:
    """Normalize a model-supplied path to a clean project-relative POSIX path."""
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned.startswith("project/"):
        cleaned = cleaned[len("project/"):]
    return cleaned


def _is_valid_tests_path(rel_path: str) -> tuple[bool, str]:
    """Ensure a project-relative path stays safely inside the ``tests/`` subtree."""
    if not rel_path:
        return False, "path must be non-empty"
    try:
        validate_relative_path(rel_path)
    except ValueError as exc:
        return False, str(exc)
    if not rel_path.startswith("tests/") or rel_path == "tests":
        return False, f"test artifact path must start with 'tests/' (got {rel_path!r})"
    return True, ""


def _is_valid_app_path(rel_path: str) -> tuple[bool, str]:
    """Ensure an APP_BUG target_file is a valid project-relative path outside ``tests/``."""
    if not rel_path:
        return False, "APP_BUG target_file must be non-empty"
    try:
        validate_relative_path(rel_path)
    except ValueError as exc:
        return False, str(exc)
    folded = rel_path.casefold()
    if folded == "tests" or folded.startswith("tests/"):
        return False, f"APP_BUG target_file cannot be under 'tests/' (got {rel_path!r})"
    return True, ""


def _validate_suite_payload(payload: Any, *, require_test_py: bool = True) -> list[str]:
    """Validate the JSON envelope returned by write_suite or extend_suite."""
    if not isinstance(payload, dict):
        return ["Response must be a JSON object with 'files' and 'test_plan'."]

    files = payload.get("files")
    if not isinstance(files, list) or not files:
        return ["Response must contain a non-empty 'files' list."]

    errors: list[str] = []
    has_test_module = False
    for idx, entry in enumerate(files):
        if not isinstance(entry, dict):
            errors.append(f"files[{idx}] must be an object with 'path' and 'content'.")
            continue
        raw_path = entry.get("path")
        content = entry.get("content")
        if not isinstance(raw_path, str) or not raw_path.strip():
            errors.append(f"files[{idx}].path must be a non-empty string.")
            continue
        rel_path = _normalize_project_rel(raw_path)
        ok, reason = _is_valid_tests_path(rel_path)
        if not ok:
            errors.append(f"files[{idx}].path invalid: {reason}")
        elif Path(rel_path).name.startswith("test_") and rel_path.endswith(".py"):
            has_test_module = True
        if not isinstance(content, str) or not content.strip():
            errors.append(f"files[{idx}].content for {raw_path!r} must be a non-empty string.")

    if require_test_py and not has_test_module and not errors:
        errors.append("At least one file in 'files' must match 'tests/test_*.py'.")

    test_plan = payload.get("test_plan")
    if test_plan is not None:
        if not isinstance(test_plan, list) or not all(isinstance(item, dict) for item in test_plan):
            errors.append("'test_plan' must be a list of objects.")

    return errors


def _check_python_syntax(files_map: dict[str, str]) -> dict[str, str]:
    """Compile all .py entries in files_map and return path -> syntax error message."""
    syntax_errors: dict[str, str] = {}
    for rel_path, content in files_map.items():
        if rel_path.endswith(".py"):
            try:
                compile(content, rel_path, "exec")
            except SyntaxError as exc:
                syntax_errors[rel_path] = f"Line {exc.lineno}: {exc.msg}"
    return syntax_errors


def _make_triage_validator(
    expected_test_ids: list[str],
    valid_app_targets: set[str],
) -> Any:
    """Create a JSON validator enforcing triage completeness, classifications, and scopes."""
    expected_set = set(expected_test_ids)

    def _validate(payload: Any) -> list[str]:
        if not isinstance(payload, dict):
            return ["Triage response must be a JSON object."]

        verdicts = payload.get("verdicts")
        if not isinstance(verdicts, list):
            return ["Triage response must include 'verdicts' as a list."]

        errors: list[str] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(verdicts):
            if not isinstance(item, dict):
                errors.append(f"verdicts[{idx}] must be an object.")
                continue
            tid = item.get("test_id")
            if not isinstance(tid, str) or not tid.strip():
                errors.append(f"verdicts[{idx}].test_id must be a non-empty string.")
            elif tid in seen_ids:
                errors.append(f"Duplicate verdict for test_id {tid!r}; provide exactly one per failure.")
            else:
                seen_ids.add(tid)
                if tid not in expected_set:
                    errors.append(
                        f"Unexpected test_id {tid!r} not in failing set {sorted(expected_set)}."
                    )

            cls_name = item.get("classification")
            if cls_name not in _VALID_CLASSIFICATIONS:
                errors.append(
                    f"verdicts[{idx}].classification must be one of "
                    f"{sorted(_VALID_CLASSIFICATIONS)} (got {cls_name!r})."
                )

            conf = item.get("confidence", 0.8)
            if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
                errors.append(f"verdicts[{idx}].confidence must be a number between 0 and 1.")
                conf_val = 0.8
            else:
                conf_val = float(conf)

            # Enforce APP_BUG target_file rules when confidence >= 0.6 (lower confidence
            # is downgraded to AMBIGUOUS per TRIAGE_SYSTEM rules).
            if cls_name == "APP_BUG" and conf_val >= 0.6:
                raw_target = item.get("target_file")
                if not isinstance(raw_target, str) or not raw_target.strip():
                    errors.append(
                        f"APP_BUG verdict for {tid!r} must specify a non-empty 'target_file'."
                    )
                else:
                    norm_target = _normalize_project_rel(raw_target)
                    ok_app, app_reason = _is_valid_app_path(norm_target)
                    if not ok_app:
                        errors.append(f"APP_BUG target_file invalid for {tid!r}: {app_reason}")
                    elif valid_app_targets and norm_target not in valid_app_targets:
                        errors.append(
                            f"APP_BUG target_file {norm_target!r} for {tid!r} is not a known "
                            f"project file ({sorted(valid_app_targets)})."
                        )

        missing_ids = [tid for tid in expected_test_ids if tid not in seen_ids]
        if missing_ids:
            errors.append(f"Missing triage verdicts for failing tests: {missing_ids}.")

        updates = payload.get("test_file_updates", [])
        if not isinstance(updates, list):
            errors.append("'test_file_updates' must be a list of {path, content} objects.")
        else:
            for idx, upd in enumerate(updates):
                if not isinstance(upd, dict):
                    errors.append(f"test_file_updates[{idx}] must be an object.")
                    continue
                raw_path = upd.get("path")
                content = upd.get("content")
                if not isinstance(raw_path, str) or not raw_path.strip():
                    errors.append(f"test_file_updates[{idx}].path must be a non-empty string.")
                else:
                    norm_path = _normalize_project_rel(raw_path)
                    ok_test, test_reason = _is_valid_tests_path(norm_path)
                    if not ok_test:
                        errors.append(f"test_file_updates[{idx}].path invalid: {test_reason}")
                if not isinstance(content, str) or not content.strip():
                    errors.append(f"test_file_updates[{idx}].content must be a non-empty string.")

        return errors

    return _validate


class TestingAgent(BaseAgent):
    """MCP-backed testing agent that writes pytest suites and triages test failures."""

    __test__ = False
    role: ClassVar[str] = "testing"

    async def _read_app_files(self) -> dict[str, str]:
        """List and read all non-test files under ``project/`` via MCP."""
        mcp_paths = await self.artifacts.list("project/")
        app_mcp = [
            p for p in mcp_paths
            if not p.casefold().startswith("project/tests/")
            and p.casefold() != "project/tests"
        ]
        if not app_mcp:
            return {}
        raw = await self.artifacts.read_many(app_mcp)
        return {p.removeprefix("project/"): content for p, content in raw.items()}

    async def _read_test_files(self) -> dict[str, str]:
        """List and read all existing files under ``project/tests/`` via MCP."""
        mcp_paths = await self.artifacts.list("project/")
        test_mcp = [p for p in mcp_paths if p.casefold().startswith("project/tests/")]
        if not test_mcp:
            return {}
        raw = await self.artifacts.read_many(test_mcp)
        return {p.removeprefix("project/"): content for p, content in raw.items()}

    async def _repair_test_syntax(
        self,
        system_instruction: str,
        base_prompt: str,
        files_map: dict[str, str],
        scope_label: str,
    ) -> dict[str, str]:
        """Perform one targeted LLM repair round if any generated test .py file fails compile()."""
        syntax_errors = _check_python_syntax(files_map)
        if not syntax_errors:
            return files_map

        self.log_event("testing_syntax_repair_start", scope=scope_label, errors=syntax_errors)
        broken_desc = "\n".join(f"- {p}: {msg}" for p, msg in syntax_errors.items())
        broken_bodies = "\n\n".join(
            f"--- BROKEN TEST FILE: {p} ---\n{files_map[p]}" for p in syntax_errors
        )
        repair_prompt = (
            f"{base_prompt}\n\n"
            "The following Python test files failed `compile()` with syntax errors:\n"
            f"{broken_desc}\n\n"
            f"{broken_bodies}\n\n"
            "Return ONLY valid JSON (`{\"files\": [...], \"test_plan\": [...]}`) with corrected "
            "complete contents for the broken files under `tests/`."
        )
        repaired_payload = await self.ask_json(
            system_instruction,
            repair_prompt,
            validator=lambda obj: _validate_suite_payload(obj, require_test_py=False),
        )
        merged = dict(files_map)
        for entry in repaired_payload.get("files", []):
            rel = _normalize_project_rel(entry["path"])
            ok, _ = _is_valid_tests_path(rel)
            if ok:
                merged[rel] = entry["content"]

        remaining = _check_python_syntax(merged)
        if remaining:
            detail = "; ".join(f"{p} ({msg})" for p, msg in remaining.items())
            raise ValueError(f"Test file syntax error persists after repair ({scope_label}): {detail}")
        return merged

    async def write_suite(self, plan: dict, implemented: list[dict]) -> list[str]:
        """Generate the initial pytest suite and ``reports/test_plan.json`` over MCP.

        Args:
            plan: Validated ``build_plan.json`` dictionary.
            implemented: AST-extracted public interface from ``code_inspect``.

        Returns:
            Sorted list of project-relative paths written under ``tests/``.

        Raises:
            ValueError: If generated test Python files fail compilation after one repair round.
        """
        self.log_event("testing_write_suite_start")
        brief = await self.read("brief.md")
        await self.read("build_plan.json")
        app_files = await self._read_app_files()
        drifts = interface_drift(plan, implemented)

        strategy = plan.get("test_strategy") if isinstance(plan.get("test_strategy"), dict) else {}
        raw_target = strategy.get("target_count", self.settings.target_tests)
        target_count = max(
            self.settings.min_tests,
            raw_target if isinstance(raw_target, int) and not isinstance(raw_target, bool) else self.settings.target_tests,
        )

        prompt = build_write_suite_prompt(
            run_id=self.run_id,
            agent_name=self.name,
            brief=brief,
            plan=plan,
            implemented=implemented,
            drifts=drifts,
            app_files=app_files,
            target_count=target_count,
        )
        payload = await self.ask_json(TEST_WRITER_SYSTEM, prompt, validator=_validate_suite_payload)

        files_map: dict[str, str] = {}
        for entry in payload["files"]:
            rel = _normalize_project_rel(entry["path"])
            files_map[rel] = entry["content"]

        files_map = await self._repair_test_syntax(TEST_WRITER_SYSTEM, prompt, files_map, "write_suite")

        written: list[str] = []
        for rel_path in sorted(files_map):
            await self.write(self.project_path(rel_path), files_map[rel_path])
            written.append(rel_path)

        test_plan_entries = payload.get("test_plan") if isinstance(payload.get("test_plan"), list) else []
        test_plan_doc = {
            "target_count": target_count,
            "files": written,
            "tests": test_plan_entries,
        }
        await self.write("reports/test_plan.json", json.dumps(test_plan_doc, indent=2, ensure_ascii=False) + "\n")
        self.log_event("testing_write_suite_done", files=written, test_plan_count=len(test_plan_entries))
        return written

    async def extend_suite(
        self,
        plan: dict,
        implemented: list[dict],
        current: int,
        needed: int,
        problems: list[dict],
    ) -> list[str]:
        """Extend the test suite to reach ``needed`` tests and repair ``audit_tests`` violations.

        Args:
            plan: Parsed ``build_plan.json`` dictionary.
            implemented: AST-extracted public symbols.
            current: Currently collected test count.
            needed: Target minimum test count.
            problems: Static audit problem dicts from :func:`audit_tests`.

        Returns:
            Sorted list of project-relative test file paths created or updated.
        """
        self.log_event(
            "testing_extend_suite_start",
            current=current,
            needed=needed,
            problem_count=len(problems),
        )
        brief = await self.read("brief.md")
        app_files = await self._read_app_files()
        existing_tests = await self._read_test_files()

        prompt = build_extend_suite_prompt(
            run_id=self.run_id,
            agent_name=self.name,
            brief=brief,
            plan=plan,
            implemented=implemented,
            current_count=current,
            needed_count=needed,
            problems=problems,
            existing_tests=existing_tests,
            app_files=app_files,
        )
        payload = await self.ask_json(
            TEST_EXTENDER_SYSTEM,
            prompt,
            validator=lambda obj: _validate_suite_payload(obj, require_test_py=False),
        )

        files_map: dict[str, str] = {}
        for entry in payload["files"]:
            rel = _normalize_project_rel(entry["path"])
            files_map[rel] = entry["content"]

        files_map = await self._repair_test_syntax(TEST_EXTENDER_SYSTEM, prompt, files_map, "extend_suite")

        written: list[str] = []
        for rel_path in sorted(files_map):
            await self.write(self.project_path(rel_path), files_map[rel_path])
            written.append(rel_path)

        new_plan_items = payload.get("test_plan")
        if isinstance(new_plan_items, list) and new_plan_items:
            existing_plan_raw = await self.read_optional("reports/test_plan.json")
            merged_tests: list[dict] = []
            if existing_plan_raw:
                try:
                    parsed = json.loads(existing_plan_raw)
                    if isinstance(parsed, dict) and isinstance(parsed.get("tests"), list):
                        merged_tests = list(parsed["tests"])
                except json.JSONDecodeError:
                    merged_tests = []
            by_id = {
                str(item.get("test_id", idx)): item
                for idx, item in enumerate(merged_tests)
                if isinstance(item, dict)
            }
            for item in new_plan_items:
                if isinstance(item, dict):
                    by_id[str(item.get("test_id", len(by_id)))] = item
            updated_files = sorted(set(existing_tests) | set(written))
            await self.write(
                "reports/test_plan.json",
                json.dumps(
                    {"target_count": needed, "files": updated_files, "tests": list(by_id.values())},
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
            )

        self.log_event("testing_extend_suite_done", files=written)
        return written

    def _collect_referenced_app_files(
        self,
        plan: dict,
        summary: TestSummary,
        all_app_files: dict[str, str],
    ) -> dict[str, str]:
        """Select app modules referenced in failure tracebacks plus public_interface modules."""
        wanted: set[str] = set()
        for item in plan.get("public_interface") or []:
            if isinstance(item, dict) and isinstance(item.get("module"), str):
                wanted.add(item["module"])

        for failure in summary.failures:
            tb = str(failure.get("traceback") or "")
            for match in _TRACEBACK_FILE_RE.finditer(tb):
                raw = match.group(1).replace("\\", "/")
                for app_rel in all_app_files:
                    if raw == app_rel or raw.endswith("/" + app_rel):
                        wanted.add(app_rel)

        selected = {rel: all_app_files[rel] for rel in sorted(wanted) if rel in all_app_files}
        if not selected:
            # Fall back to all Python app files so triage never lacks implementation context.
            selected = {
                rel: content for rel, content in sorted(all_app_files.items()) if rel.endswith(".py")
            }
        return selected

    @staticmethod
    def _audit_candidate_update(
        rel_path: str,
        content: str,
        package: str,
        app_files: dict[str, str],
    ) -> tuple[bool, list[dict], str]:
        """Verify that a candidate test file compiles and passes audit_tests in an isolated temp dir."""
        if not rel_path.endswith(".py"):
            return True, [], ""

        try:
            compile(content, rel_path, "exec")
        except SyntaxError as exc:
            return False, [], f"SyntaxError at line {exc.lineno}: {exc.msg}"

        # Stage minimal local module stubs so audit_tests recognizes package/example imports,
        # then audit the candidate file before publishing anything over MCP.
        with tempfile.TemporaryDirectory(prefix="ai-coder-audit-") as tmp_dir:
            root = Path(tmp_dir)
            if package:
                pkg_init = root / package / "__init__.py"
                pkg_init.parent.mkdir(parents=True, exist_ok=True)
                pkg_init.write_text("", encoding="utf-8")
            for app_rel in app_files:
                top = app_rel.split("/", 1)[0]
                if "/" in app_rel:
                    (root / top).mkdir(parents=True, exist_ok=True)
                elif top.endswith(".py"):
                    (root / top).write_text("", encoding="utf-8")

            target = root / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

            # If updating a non-test_*.py helper (e.g. conftest.py), copy it under a synthetic
            # test_ prefix only if needed? No: audit_tests specifically targets tests/test_*.py.
            problems = audit_tests(root)
            if problems:
                reason = "; ".join(p["problem"] for p in problems)
                return False, problems, reason

        return True, [], ""

    async def triage(
        self,
        plan: dict,
        implemented: list[dict],
        summary: TestSummary,
        attempt: int,
        history: list[dict],
        disputes: list[dict],
    ) -> dict:
        """Triage every failing/erroring test into APP_BUG, TEST_BUG, ENVIRONMENT, or AMBIGUOUS.

        Applies ``test_file_updates`` via MCP only if each updated file compiles AND passes
        :func:`audit_tests` checks (skipping and logging rejected updates). Saves
        ``reports/triage_attempt_<attempt>.json`` via MCP.

        Args:
            plan: Parsed ``build_plan.json`` dictionary.
            implemented: AST-extracted public symbols from the current project.
            summary: Latest :class:`TestSummary` with failing test details.
            attempt: Retry round index (1..max_test_retries).
            history: Prior triage records across earlier attempts.
            disputes: Disputes raised by ``coding_agent`` in the previous round.

        Returns:
            Dictionary containing ``verdicts``, ``test_file_updates``, ``summary``,
            ``applied_updates``, and ``rejected_updates``.
        """
        expected_test_ids = list(dict.fromkeys(f["test_id"] for f in summary.failures))
        self.log_event(
            "testing_triage_start",
            attempt=attempt,
            failure_count=len(expected_test_ids),
            dispute_count=len(disputes),
        )
        if not expected_test_ids:
            empty_report = {
                "attempt": attempt,
                "verdicts": [],
                "test_file_updates": [],
                "summary": "No failing tests to triage.",
                "applied_updates": [],
                "rejected_updates": [],
            }
            await self.write(
                f"reports/triage_attempt_{attempt}.json",
                json.dumps(empty_report, indent=2, ensure_ascii=False) + "\n",
            )
            return empty_report

        brief = await self.read("brief.md")
        all_app_files = await self._read_app_files()
        all_test_files = await self._read_test_files()
        drifts = interface_drift(plan, implemented)

        # Ensure every failing test file's full source is included (plus any other test_*.py).
        referenced_app = self._collect_referenced_app_files(plan, summary, all_app_files)

        planned_owned_files = {
            f
            for task in (plan.get("tasks") or [])
            if isinstance(task, dict)
            for f in (task.get("files") or [])
            if isinstance(f, str)
        }
        valid_app_targets = set(all_app_files.keys()) | planned_owned_files

        prompt = build_triage_prompt(
            run_id=self.run_id,
            agent_name=self.name,
            attempt=attempt,
            brief=brief,
            plan=plan,
            implemented=implemented,
            drifts=drifts,
            summary=summary,
            failing_test_files=all_test_files,
            referenced_app_files=referenced_app,
            history=history,
            disputes=disputes,
        )
        validator = _make_triage_validator(expected_test_ids, valid_app_targets)
        payload = await self.ask_json(TRIAGE_SYSTEM, prompt, validator=validator)

        normalized_verdicts: list[dict] = []
        for raw_v in payload["verdicts"]:
            verdict = dict(raw_v)
            conf = float(verdict.get("confidence", 0.8))
            verdict["confidence"] = conf
            if verdict["classification"] == "APP_BUG":
                if conf < 0.6:
                    # Enforce TRIAGE_SYSTEM rule: APP_BUG with confidence < 0.6 -> AMBIGUOUS.
                    self.log_event(
                        "triage_low_confidence_downgraded",
                        test_id=verdict["test_id"],
                        confidence=conf,
                    )
                    verdict["classification"] = "AMBIGUOUS"
                    verdict["target_file"] = ""
                else:
                    verdict["target_file"] = _normalize_project_rel(str(verdict["target_file"]))
            else:
                raw_tf = str(verdict.get("target_file") or "").strip()
                verdict["target_file"] = _normalize_project_rel(raw_tf) if raw_tf else ""
            normalized_verdicts.append(verdict)

        package = str(plan.get("package") or "")
        applied_updates: list[str] = []
        rejected_updates: list[dict] = []
        raw_updates = payload.get("test_file_updates") or []

        for upd in raw_updates:
            rel_path = _normalize_project_rel(upd["path"])
            content = upd["content"]
            ok_audit, probs, reason = self._audit_candidate_update(
                rel_path, content, package, all_app_files
            )
            if not ok_audit:
                rejected_entry = {
                    "path": rel_path,
                    "reason": reason,
                    "problems": probs,
                }
                rejected_updates.append(rejected_entry)
                self.log_event(
                    "testing_triage_update_rejected",
                    attempt=attempt,
                    path=rel_path,
                    reason=reason,
                )
                continue

            await self.write(self.project_path(rel_path), content)
            applied_updates.append(rel_path)

        result = {
            "attempt": attempt,
            "verdicts": normalized_verdicts,
            "test_file_updates": raw_updates,
            "summary": str(payload.get("summary") or ""),
            "applied_updates": applied_updates,
            "rejected_updates": rejected_updates,
        }
        await self.write(
            f"reports/triage_attempt_{attempt}.json",
            json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        )
        self.log_event(
            "testing_triage_done",
            attempt=attempt,
            applied_updates=applied_updates,
            rejected_count=len(rejected_updates),
        )
        return result
