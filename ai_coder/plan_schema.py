# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/plan_schema.py — Validate, query, and render build_plan.json artifacts.
"""Schema validation, dependency wave scheduling, and Markdown rendering for build plans."""

from __future__ import annotations

import keyword
import re
import sys
from typing import Any

from ai_coder.run_store import validate_relative_path

_REQ_ID_RE = re.compile(r"^REQ-\d+$")
_PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_VALID_PRIORITIES = ("must", "should")
_VALID_KINDS = ("function", "class", "method")
_VALID_SIG_PREFIXES = ("def ", "class ", "async def ")
GENERATED_RUNTIME_DEPENDENCIES = frozenset({"mcp", "streamlit"})
PROJECT_TEST_SCRIPT = "scripts/run_all_tests.py"
_ALLOWED_DEPENDENCIES = GENERATED_RUNTIME_DEPENDENCIES | {"pytest"}
_MIN_TASKS = 2
_MAX_TASKS = 8
_MIN_TARGET_TESTS = 10


def _is_valid_project_rel_path(path: Any) -> tuple[bool, str]:
    """Check that a plan file path is a clean project-relative POSIX path without tests/."""
    if not isinstance(path, str) or not path.strip():
        return False, "must be a non-empty string"
    if path.startswith("/") or ".." in path.split("/"):
        return False, f"must be project-relative without '..': {path!r}"
    try:
        validate_relative_path(path)
    except ValueError as exc:
        return False, f"invalid path {path!r}: {exc}"
    return True, ""


def _is_under_tests(path: str) -> bool:
    """Return True if a project-relative path targets the tests/ directory."""
    folded = path.casefold()
    return folded == "tests" or folded.startswith("tests/")


def required_files(plan: dict) -> list[str]:
    """Return the deduplicated list of project-relative files that must be owned by tasks.

    Args:
        plan: Parsed build_plan.json dictionary.

    Returns:
        Ordered, deduplicated list of required project-relative POSIX file paths.
    """
    package = plan.get("package", "")
    files: list[str] = []
    seen: set[str] = set()

    def _add(path: Any) -> None:
        if isinstance(path, str) and path and path not in seen:
            seen.add(path)
            files.append(path)

    if isinstance(package, str) and package:
        _add(f"{package}/__init__.py")
        _add(f"{package}/__main__.py")
    _add("example.py")
    _add("README.md")
    _add("requirements.txt")

    public_interface = plan.get("public_interface")
    if isinstance(public_interface, list):
        for item in public_interface:
            if isinstance(item, dict):
                _add(item.get("module"))

    external_services = plan.get("external_services")
    if isinstance(external_services, list):
        for svc in external_services:
            if isinstance(svc, dict):
                _add(svc.get("fixture"))

    return files


def file_owner(plan: dict, project_rel_path: str) -> str | None:
    """Return the task ID that owns project_rel_path, or None if unowned.

    Args:
        plan: Parsed build_plan.json dictionary.
        project_rel_path: Project-relative POSIX path (e.g. 'daily_digest/core.py').

    Returns:
        Owning task ID string, or None when no task lists the file.
    """
    normalized = project_rel_path.lstrip("./") if project_rel_path.startswith("./") else project_rel_path
    tasks = plan.get("tasks")
    if not isinstance(tasks, list):
        return None
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_files = task.get("files")
        if isinstance(task_files, list) and normalized in task_files:
            task_id = task.get("id")
            return task_id if isinstance(task_id, str) else None
    return None


def task_waves(plan: dict) -> list[list[str]]:
    """Compute parallel execution waves for the task DAG using Kahn's algorithm.

    Tasks in wave 0 have no dependencies; wave k contains tasks whose dependencies
    all appear in earlier waves. Within each wave, the original task order in the
    plan is preserved for deterministic scheduling.

    Args:
        plan: Parsed build_plan.json dictionary containing a 'tasks' list.

    Returns:
        List of waves, where each wave is a list of task IDs runnable in parallel.

    Raises:
        ValueError: If tasks are malformed, reference unknown dependencies, or contain a cycle.
    """
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("Build plan must contain a non-empty 'tasks' list.")

    order: list[str] = []
    deps_map: dict[str, list[str]] = {}
    for task in tasks:
        if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task["id"]:
            raise ValueError("Every task must be an object with a non-empty string 'id'.")
        tid = task["id"]
        if tid in deps_map:
            raise ValueError(f"Duplicate task ID: {tid!r}")
        raw_deps = task.get("depends_on", [])
        if not isinstance(raw_deps, list) or not all(isinstance(d, str) for d in raw_deps):
            raise ValueError(f"Task {tid!r} 'depends_on' must be a list of task IDs.")
        order.append(tid)
        deps_map[tid] = list(dict.fromkeys(raw_deps))

    known = set(order)
    in_degree: dict[str, int] = {tid: 0 for tid in order}
    dependents: dict[str, list[str]] = {tid: [] for tid in order}
    for tid in order:
        for dep in deps_map[tid]:
            if dep not in known:
                raise ValueError(f"Task {tid!r} depends on unknown task {dep!r}.")
            if dep == tid:
                raise ValueError(f"Task {tid!r} cannot depend on itself.")
            in_degree[tid] += 1
            dependents[dep].append(tid)

    order_index = {tid: idx for idx, tid in enumerate(order)}
    ready = [tid for tid in order if in_degree[tid] == 0]
    waves: list[list[str]] = []
    scheduled = 0

    while ready:
        waves.append(ready)
        scheduled += len(ready)
        next_ready: list[str] = []
        for tid in ready:
            for child in dependents[tid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    next_ready.append(child)
        # Keep deterministic ordering matching the plan's original task list.
        next_ready.sort(key=lambda t: order_index[t])
        ready = next_ready

    if scheduled != len(order):
        stuck = [tid for tid in order if in_degree[tid] > 0]
        raise ValueError(f"Task dependency graph contains a cycle involving: {', '.join(stuck)}")

    return waves


def validate_build_plan(plan: Any) -> list[str]:
    """Validate a build_plan.json structure and return human-readable error messages.

    An empty list means the plan satisfies all structural, dependency, ownership,
    coverage, and generated-project policy constraints.

    Args:
        plan: Candidate parsed JSON object representing a build plan.

    Returns:
        List of validation error strings (empty if valid).
    """
    if not isinstance(plan, dict):
        return ["Build plan must be a JSON object."]

    errors: list[str] = []

    # 1. Project metadata and package name.
    project_name = plan.get("project_name")
    if not isinstance(project_name, str) or not project_name.strip():
        errors.append("project_name must be a non-empty string.")

    summary = plan.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary must be a non-empty string.")

    package = plan.get("package")
    valid_package = False
    if not isinstance(package, str) or not _PACKAGE_RE.fullmatch(package):
        errors.append(
            f"package must be a lowercase Python identifier (got {package!r})."
        )
    elif keyword.iskeyword(package):
        errors.append(f"package {package!r} cannot be a Python keyword.")
    elif package in sys.stdlib_module_names:
        errors.append(
            f"package {package!r} conflicts with a Python standard library module name."
        )
    elif package in _ALLOWED_DEPENDENCIES:
        errors.append(f"package {package!r} conflicts with a supported dependency name.")
    else:
        valid_package = True

    # 2. Requirements.
    req_ids: set[str] = set()
    must_req_ids: set[str] = set()
    requirements = plan.get("requirements")
    if not isinstance(requirements, list) or not requirements:
        errors.append("requirements must be a non-empty list.")
    else:
        for idx, req in enumerate(requirements):
            if not isinstance(req, dict):
                errors.append(f"requirements[{idx}] must be an object.")
                continue
            rid = req.get("id")
            if not isinstance(rid, str) or not _REQ_ID_RE.fullmatch(rid):
                errors.append(f"requirements[{idx}].id must match 'REQ-<digits>' (got {rid!r}).")
            elif rid in req_ids:
                errors.append(f"Duplicate requirement ID: {rid!r}.")
            else:
                req_ids.add(rid)
            text = req.get("text")
            if not isinstance(text, str) or not text.strip():
                errors.append(f"Requirement {rid or idx} must have non-empty 'text'.")
            quote = req.get("source_quote")
            if not isinstance(quote, str) or not quote.strip():
                errors.append(f"Requirement {rid or idx} must have a non-empty 'source_quote'.")
            priority = req.get("priority")
            if priority not in _VALID_PRIORITIES:
                errors.append(
                    f"Requirement {rid or idx} priority must be 'must' or 'should' (got {priority!r})."
                )
            elif priority == "must" and isinstance(rid, str) and rid in req_ids:
                must_req_ids.add(rid)

    # 3. Assumptions and edge cases must reference existing REQ IDs.
    assumptions = plan.get("assumptions")
    if not isinstance(assumptions, list):
        errors.append("assumptions must be a list.")
    else:
        for idx, item in enumerate(assumptions):
            if not isinstance(item, dict):
                errors.append(f"assumptions[{idx}] must be an object.")
                continue
            aid = item.get("id") or f"assumptions[{idx}]"
            if not isinstance(item.get("text"), str) or not item["text"].strip():
                errors.append(f"Assumption {aid} must have non-empty 'text'.")
            refs = item.get("req_ids")
            if not isinstance(refs, list) or not refs:
                errors.append(f"Assumption {aid} must reference at least one REQ ID in 'req_ids'.")
            else:
                for ref in refs:
                    if not isinstance(ref, str) or ref not in req_ids:
                        errors.append(f"Assumption {aid} references unknown requirement ID {ref!r}.")

    edge_cases = plan.get("edge_cases")
    if not isinstance(edge_cases, list):
        errors.append("edge_cases must be a list.")
    else:
        for idx, item in enumerate(edge_cases):
            if not isinstance(item, dict):
                errors.append(f"edge_cases[{idx}] must be an object.")
                continue
            eid = item.get("id") or f"edge_cases[{idx}]"
            if not isinstance(item.get("text"), str) or not item["text"].strip():
                errors.append(f"Edge case {eid} must have non-empty 'text'.")
            if not isinstance(item.get("expected_behavior"), str) or not item["expected_behavior"].strip():
                errors.append(f"Edge case {eid} must have non-empty 'expected_behavior'.")
            refs = item.get("req_ids")
            if not isinstance(refs, list) or not refs:
                errors.append(f"Edge case {eid} must reference at least one REQ ID in 'req_ids'.")
            else:
                for ref in refs:
                    if not isinstance(ref, str) or ref not in req_ids:
                        errors.append(f"Edge case {eid} references unknown requirement ID {ref!r}.")

    # 4. Public interface.
    public_interface = plan.get("public_interface")
    if not isinstance(public_interface, list) or not public_interface:
        errors.append("public_interface must be a non-empty list.")
    else:
        for idx, item in enumerate(public_interface):
            if not isinstance(item, dict):
                errors.append(f"public_interface[{idx}] must be an object.")
                continue
            name = item.get("name")
            label = name if isinstance(name, str) and name else f"public_interface[{idx}]"
            if not isinstance(name, str) or not name.strip():
                errors.append(f"public_interface[{idx}] must have a non-empty 'name'.")
            module = item.get("module")
            ok_path, path_err = _is_valid_project_rel_path(module)
            if not ok_path:
                errors.append(f"public_interface {label} module {path_err}.")
            elif valid_package and not module.startswith(f"{package}/"):
                errors.append(
                    f"public_interface {label} module {module!r} must live under '{package}/'."
                )
            kind = item.get("kind")
            if kind not in _VALID_KINDS:
                errors.append(
                    f"public_interface {label} kind must be one of {sorted(_VALID_KINDS)} (got {kind!r})."
                )
            sig = item.get("signature")
            if not isinstance(sig, str) or not sig.strip().startswith(_VALID_SIG_PREFIXES):
                errors.append(
                    f"public_interface {label} signature must start with 'def ', 'class ', or 'async def ' "
                    f"(got {sig!r})."
                )
            refs = item.get("req_ids")
            if not isinstance(refs, list) or not refs:
                errors.append(f"public_interface {label} must include non-empty 'req_ids'.")
            else:
                for ref in refs:
                    if not isinstance(ref, str) or ref not in req_ids:
                        errors.append(
                            f"public_interface {label} references unknown requirement ID {ref!r}."
                        )

    # 5. External services.
    external_services = plan.get("external_services", [])
    if not isinstance(external_services, list):
        errors.append("external_services must be a list.")
    else:
        for idx, svc in enumerate(external_services):
            if not isinstance(svc, dict):
                errors.append(f"external_services[{idx}] must be an object.")
                continue
            fixture = svc.get("fixture")
            ok_path, path_err = _is_valid_project_rel_path(fixture)
            if not ok_path:
                errors.append(f"external_services[{idx}].fixture {path_err}.")
            elif _is_under_tests(fixture):
                errors.append(
                    f"external_services[{idx}].fixture {fixture!r} must not be under 'tests/'."
                )

    # 6. Entry point.
    entry_point = plan.get("entry_point")
    if not isinstance(entry_point, dict):
        errors.append("entry_point must be an object with 'module' and 'launch_command'.")
    else:
        if not isinstance(entry_point.get("module"), str) or not entry_point["module"].strip():
            errors.append("entry_point.module must be a non-empty string.")
        if not isinstance(entry_point.get("launch_command"), str) or not entry_point["launch_command"].strip():
            errors.append("entry_point.launch_command must be a non-empty string.")

    # 7. Plan entries are package names from the supported runtime and test libraries.
    dependencies = plan.get("dependencies")
    if not isinstance(dependencies, list) or not all(isinstance(d, str) for d in dependencies):
        errors.append("dependencies must be a list of package name strings.")
    else:
        disallowed = [d for d in dependencies if d not in _ALLOWED_DEPENDENCIES]
        if disallowed:
            errors.append(
                f"dependencies may include only {', '.join(sorted(_ALLOWED_DEPENDENCIES))}; "
                f"disallowed: {', '.join(disallowed)}."
            )

    # 8. Tasks: count, unique IDs, file ownership, DAG acyclicity, and REQ coverage.
    tasks = plan.get("tasks")
    file_owners: dict[str, str] = {}
    declared_files: set[str] = set()
    covered_reqs: set[str] = set()
    if not isinstance(tasks, list):
        errors.append("tasks must be a list.")
    else:
        if not (_MIN_TASKS <= len(tasks) <= _MAX_TASKS):
            errors.append(
                f"tasks must contain between {_MIN_TASKS} and {_MAX_TASKS} tasks (got {len(tasks)})."
            )
        task_ids: set[str] = set()
        for idx, task in enumerate(tasks):
            if not isinstance(task, dict):
                errors.append(f"tasks[{idx}] must be an object.")
                continue
            tid = task.get("id")
            if not isinstance(tid, str) or not tid.strip():
                errors.append(f"tasks[{idx}].id must be a non-empty string.")
                tid = f"tasks[{idx}]"
            elif tid in task_ids:
                errors.append(f"Duplicate task ID: {tid!r}.")
            else:
                task_ids.add(tid)

            task_files = task.get("files")
            if not isinstance(task_files, list) or not task_files:
                errors.append(f"Task {tid} must own at least one file in 'files'.")
            else:
                for fpath in task_files:
                    ok_path, path_err = _is_valid_project_rel_path(fpath)
                    if not ok_path:
                        errors.append(f"Task {tid} file {path_err}.")
                        continue
                    if _is_under_tests(fpath):
                        errors.append(
                            f"Task {tid} cannot own test file {fpath!r} (files under 'tests/' belong to testing_agent)."
                        )
                        continue
                    # A single file may have multiple spellings on Windows and macOS.
                    key = fpath.casefold()
                    if key in file_owners:
                        errors.append(
                            f"Duplicate file ownership for {fpath!r}: already listed by {file_owners[key]}."
                        )
                    else:
                        file_owners[key] = tid
                    declared_files.add(fpath)

            task_reqs = task.get("req_ids", [])
            if not isinstance(task_reqs, list):
                errors.append(f"Task {tid} 'req_ids' must be a list.")
            else:
                for ref in task_reqs:
                    if not isinstance(ref, str) or ref not in req_ids:
                        errors.append(f"Task {tid} references unknown requirement ID {ref!r}.")
                    else:
                        covered_reqs.add(ref)

            deps = task.get("depends_on")
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                errors.append(f"Task {tid} 'depends_on' must be a list of task IDs.")

        # Validate dependency references and acyclicity via Kahn's algorithm.
        if task_ids and all(isinstance(t, dict) and isinstance(t.get("id"), str) for t in tasks):
            try:
                task_waves(plan)
            except ValueError as exc:
                errors.append(str(exc))

    # 9. Required files must all be owned by some task.
    if valid_package:
        missing_required = [path for path in required_files(plan) if path not in declared_files]
        if missing_required:
            errors.append(
                f"Missing required files not owned by any task: {', '.join(missing_required)}."
            )

    # 10. Every "must" requirement must be covered by at least one task.
    uncovered_must = sorted(must_req_ids - covered_reqs)
    if uncovered_must:
        errors.append(
            f"Uncovered 'must' requirements not assigned to any task: {', '.join(uncovered_must)}."
        )

    # 11. Test strategy target count.
    test_strategy = plan.get("test_strategy")
    if not isinstance(test_strategy, dict):
        errors.append("test_strategy must be an object with 'target_count' >= 10.")
    else:
        target_count = test_strategy.get("target_count")
        if isinstance(target_count, bool) or not isinstance(target_count, int) or target_count < _MIN_TARGET_TESTS:
            errors.append(
                f"test_strategy.target_count must be an integer >= {_MIN_TARGET_TESTS} (got {target_count!r})."
            )

    return errors


def _md_cell(value: Any) -> str:
    """Escape pipe characters and collapse newlines for safe Markdown table cells."""
    text = str(value) if value is not None else ""
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def render_build_plan_md(plan: dict) -> str:
    """Render a build_plan.json dictionary into readable Markdown documentation.

    Args:
        plan: Parsed build_plan.json dictionary.

    Returns:
        Formatted Markdown string covering summary, requirements, assumptions,
        edge cases, public interface, tasks with waves, and test strategy.
    """
    lines: list[str] = []
    project_name = plan.get("project_name", "Untitled Project")
    package = plan.get("package", "")
    summary = plan.get("summary", "")

    lines.append(f"# Build Plan: {project_name}")
    lines.append("")
    lines.append(f"- **Package:** `{package}`")
    entry = plan.get("entry_point") or {}
    if isinstance(entry, dict) and entry.get("launch_command"):
        lines.append(f"- **Launch Command:** `{entry['launch_command']}`")
    deps = plan.get("dependencies") or []
    lines.append(f"- **Dependencies:** {', '.join(f'`{d}`' for d in deps) if deps else 'None (stdlib only)'}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(str(summary))
    lines.append("")

    # Requirements table.
    lines.append("## Requirements")
    lines.append("")
    lines.append("| ID | Priority | Description | Source Quote |")
    lines.append("| --- | --- | --- | --- |")
    for req in plan.get("requirements") or []:
        if isinstance(req, dict):
            lines.append(
                f"| {_md_cell(req.get('id'))} | {_md_cell(req.get('priority'))} "
                f"| {_md_cell(req.get('text'))} | {_md_cell(req.get('source_quote'))} |"
            )
    lines.append("")

    # Assumptions.
    assumptions = plan.get("assumptions") or []
    lines.append("## Assumptions")
    lines.append("")
    if assumptions:
        for item in assumptions:
            if isinstance(item, dict):
                reqs = ", ".join(item.get("req_ids") or [])
                lines.append(f"- **{item.get('id', 'ASM')}** ({reqs}): {item.get('text', '')}")
    else:
        lines.append("- None recorded.")
    lines.append("")

    # Edge cases.
    edge_cases = plan.get("edge_cases") or []
    lines.append("## Edge Cases")
    lines.append("")
    if edge_cases:
        for item in edge_cases:
            if isinstance(item, dict):
                reqs = ", ".join(item.get("req_ids") or [])
                lines.append(
                    f"- **{item.get('id', 'EDGE')}** ({reqs}): {item.get('text', '')} "
                    f"— Expected: {item.get('expected_behavior', '')}"
                )
    else:
        lines.append("- None recorded.")
    lines.append("")

    # I/O formats.
    io_formats = plan.get("io_formats") or []
    if io_formats:
        lines.append("## Input / Output Formats")
        lines.append("")
        for fmt in io_formats:
            if isinstance(fmt, dict):
                lines.append(f"- **{fmt.get('name', 'Format')}**: {fmt.get('description', '')}")
                if fmt.get("example"):
                    lines.append(f"  - Example: `{_md_cell(fmt['example'])}`")
        lines.append("")

    # Public interface.
    lines.append("## Public Interface")
    lines.append("")
    lines.append("| Module | Symbol | Kind | Signature | Requirements |")
    lines.append("| --- | --- | --- | --- | --- |")
    for item in plan.get("public_interface") or []:
        if isinstance(item, dict):
            reqs = ", ".join(item.get("req_ids") or [])
            lines.append(
                f"| `{_md_cell(item.get('module'))}` | `{_md_cell(item.get('name'))}` "
                f"| {_md_cell(item.get('kind'))} | `{_md_cell(item.get('signature'))}` | {_md_cell(reqs)} |"
            )
    lines.append("")

    # External services.
    external_services = plan.get("external_services") or []
    if external_services:
        lines.append("## External Services & Local Fixtures")
        lines.append("")
        for svc in external_services:
            if isinstance(svc, dict):
                lines.append(
                    f"- **{svc.get('name', 'Service')}**: fixture `{svc.get('fixture', '')}` "
                    f"(live strategy: {svc.get('live_strategy', 'none')})"
                )
        lines.append("")

    # Tasks table with computed wave numbers.
    wave_lookup: dict[str, int] = {}
    try:
        for wave_idx, wave in enumerate(task_waves(plan), start=1):
            for tid in wave:
                wave_lookup[tid] = wave_idx
    except ValueError:
        pass

    lines.append("## Task Breakdown")
    lines.append("")
    lines.append("| Wave | Task | Title | Depends On | Files | Requirements |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for task in plan.get("tasks") or []:
        if isinstance(task, dict):
            tid = str(task.get("id", ""))
            wave_str = str(wave_lookup.get(tid, "-"))
            deps_str = ", ".join(task.get("depends_on") or []) or "—"
            files_str = ", ".join(f"`{f}`" for f in (task.get("files") or []))
            reqs_str = ", ".join(task.get("req_ids") or [])
            lines.append(
                f"| {wave_str} | {_md_cell(tid)} | {_md_cell(task.get('title'))} "
                f"| {_md_cell(deps_str)} | {_md_cell(files_str)} | {_md_cell(reqs_str)} |"
            )
    lines.append("")

    # Test strategy.
    test_strategy = plan.get("test_strategy") or {}
    lines.append("## Test Strategy")
    lines.append("")
    lines.append(f"- **Target test count:** {test_strategy.get('target_count', 12)}")
    focus = test_strategy.get("focus") or []
    if focus:
        lines.append("- **Focus areas:**")
        for item in focus:
            lines.append(f"  - {item}")
    lines.append("")

    return "\n".join(lines)
