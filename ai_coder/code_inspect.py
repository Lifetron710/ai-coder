# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/code_inspect.py — AST inspection for generated public interfaces and test suites.
"""Static AST utilities to extract implemented interfaces, detect drift, and audit pytest suites."""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Any

_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache"})
_BANNED_NETWORK_MODULES = frozenset({"socket", "urllib", "requests", "urllib3", "httpx", "aiohttp"})
_SKIP_XFAIL_MARKERS = frozenset({"skip", "skipif", "xfail", "importorskip"})


def _format_func_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Reconstruct a function or method signature string using ast.unparse."""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args_str = ast.unparse(node.args)
    ret_str = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({args_str}){ret_str}"


def _format_class_signature(node: ast.ClassDef) -> str:
    """Reconstruct a class header signature string using ast.unparse."""
    parts = [ast.unparse(base) for base in node.bases]
    parts.extend(ast.unparse(kw) for kw in node.keywords)
    if parts:
        return f"class {node.name}({', '.join(parts)})"
    return f"class {node.name}"


def extract_public_interface(project_dir: Path, package: str) -> list[dict]:
    """Parse every Python file under <package>/ and extract public functions, classes, and methods.

    Files with syntax or decoding errors are skipped rather than aborting inspection and
    are reported as ``{"module": "<rel_path>", "error": "<detail>"}`` entries so callers
    can detect broken modules alongside interface drift.

    Args:
        project_dir: Root directory of the generated project (``runs/<id>/project``).
        package: Top-level Python package directory name inside ``project_dir``.

    Returns:
        List of dictionaries describing public symbols (``module``, ``name``, ``kind``,
        ``signature``) or parse errors (``module``, ``error``).
    """
    pkg_dir = project_dir / package
    if not pkg_dir.is_dir():
        return []

    py_files: list[Path] = []
    for root, dirs, files in os.walk(pkg_dir):
        dirs[:] = sorted(d for d in dirs if d not in _CACHE_DIRS)
        for fname in sorted(files):
            if fname.endswith(".py"):
                py_files.append(Path(root) / fname)

    py_files.sort(key=lambda p: p.relative_to(project_dir).as_posix())
    items: list[dict] = []

    for fpath in py_files:
        rel_posix = fpath.relative_to(project_dir).as_posix()
        try:
            source = fpath.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel_posix)
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            detail = (
                f"SyntaxError at line {exc.lineno}: {exc.msg}"
                if isinstance(exc, SyntaxError)
                else f"{type(exc).__name__}: {exc}"
            )
            items.append({"module": rel_posix, "error": detail})
            continue

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("_"):
                    continue
                items.append({
                    "module": rel_posix,
                    "name": node.name,
                    "kind": "function",
                    "signature": _format_func_signature(node),
                })
            elif isinstance(node, ast.ClassDef):
                if node.name.startswith("_"):
                    continue
                items.append({
                    "module": rel_posix,
                    "name": node.name,
                    "kind": "class",
                    "signature": _format_class_signature(node),
                })
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if member.name.startswith("_"):
                            continue
                        items.append({
                            "module": rel_posix,
                            "name": f"{node.name}.{member.name}",
                            "kind": "method",
                            "signature": _format_func_signature(member),
                        })

    return items


def _extract_param_names(signature: str, *, drop_receiver: bool) -> list[str] | None:
    """Parse a function signature string with ast.parse and return ordered parameter names."""
    header = signature.strip()
    if not header.startswith(("def ", "async def ")):
        return None
    if header.endswith(":"):
        header = header[:-1].rstrip()
    snippet = f"{header}:\n    pass\n"
    try:
        mod = ast.parse(snippet)
    except SyntaxError:
        return None
    if not mod.body or not isinstance(mod.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None

    args = mod.body[0].args
    ordered: list[str] = []
    ordered.extend(a.arg for a in args.posonlyargs)
    ordered.extend(a.arg for a in args.args)
    if drop_receiver and ordered and ordered[0] in ("self", "cls"):
        ordered = ordered[1:]
    if args.vararg is not None:
        ordered.append(f"*{args.vararg.arg}")
    ordered.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg is not None:
        ordered.append(f"**{args.kwarg.arg}")
    return ordered


def interface_drift(plan: dict, implemented: list[dict]) -> list[str]:
    """Compare build_plan.json public_interface items against AST-extracted symbols.

    Args:
        plan: Parsed ``build_plan.json`` dictionary.
        implemented: Output from :func:`extract_public_interface`.

    Returns:
        List of human-readable drift descriptions for missing symbols or mismatched
        parameter names. Empty when the implementation matches the planned interface.
    """
    planned_items = plan.get("public_interface")
    if not isinstance(planned_items, list):
        return []

    module_errors: dict[str, str] = {}
    valid_entries: list[dict] = []
    for entry in implemented:
        if not isinstance(entry, dict):
            continue
        if "error" in entry:
            mod = str(entry.get("module", ""))
            if mod:
                module_errors[mod] = str(entry["error"])
        else:
            valid_entries.append(entry)

    by_mod_and_name: dict[tuple[str, str], dict] = {}
    by_mod_and_short_method: dict[tuple[str, str], list[dict]] = {}
    by_name_any_mod: dict[str, list[str]] = {}

    for entry in valid_entries:
        mod = str(entry.get("module", ""))
        name = str(entry.get("name", ""))
        kind = str(entry.get("kind", ""))
        by_mod_and_name[(mod, name)] = entry
        by_name_any_mod.setdefault(name, []).append(mod)
        if kind == "method" and "." in name:
            short = name.rsplit(".", 1)[-1]
            by_mod_and_short_method.setdefault((mod, short), []).append(entry)
            by_name_any_mod.setdefault(short, []).append(mod)

    drifts: list[str] = []
    for item in planned_items:
        if not isinstance(item, dict):
            continue
        mod = str(item.get("module", "")).strip()
        name = str(item.get("name", "")).strip()
        kind = str(item.get("kind", "")).strip()
        plan_sig = str(item.get("signature", "")).strip()
        if not mod or not name:
            continue

        matched = by_mod_and_name.get((mod, name))
        if matched is None and kind == "method":
            candidates = by_mod_and_short_method.get((mod, name), [])
            if candidates:
                matched = candidates[0]

        if matched is None:
            if mod in module_errors:
                drifts.append(
                    f"Missing {kind or 'symbol'} '{name}' in {mod} "
                    f"(module failed to parse: {module_errors[mod]})"
                )
            elif name in by_name_any_mod:
                other_mods = ", ".join(sorted(set(by_name_any_mod[name])))
                drifts.append(
                    f"Missing {kind or 'symbol'} '{name}' in {mod} "
                    f"(implemented in {other_mods} instead)"
                )
            else:
                drifts.append(f"Missing {kind or 'symbol'} '{name}' in {mod}")
            continue

        impl_kind = str(matched.get("kind", ""))
        if kind and impl_kind and kind != impl_kind:
            drifts.append(
                f"Kind mismatch for '{name}' in {mod}: planned '{kind}', implemented '{impl_kind}'"
            )
            continue

        if kind in ("function", "method") or plan_sig.startswith(("def ", "async def ")):
            drop_recv = kind == "method" or impl_kind == "method"
            planned_params = _extract_param_names(plan_sig, drop_receiver=drop_recv)
            impl_params = _extract_param_names(str(matched.get("signature", "")), drop_receiver=drop_recv)
            if planned_params is not None and impl_params is not None and planned_params != impl_params:
                drifts.append(
                    f"Parameter mismatch for '{name}' in {mod}: "
                    f"planned {planned_params}, implemented {impl_params}"
                )

    return drifts


def _discover_local_modules(project_dir: Path) -> set[str]:
    """Identify local package and module names inside project_dir allowed for test imports."""
    allowed = {"pytest", "tests", "conftest"}
    if not project_dir.is_dir():
        return allowed

    for entry in project_dir.iterdir():
        if entry.name.startswith(".") or entry.name in _CACHE_DIRS or entry.name == "fixtures":
            continue
        if entry.is_dir():
            allowed.add(entry.name)
        elif entry.is_file() and entry.suffix == ".py":
            allowed.add(entry.stem)

    tests_dir = project_dir / "tests"
    if tests_dir.is_dir():
        for entry in tests_dir.iterdir():
            if entry.is_file() and entry.suffix == ".py":
                allowed.add(entry.stem)
            elif entry.is_dir() and entry.name not in _CACHE_DIRS and entry.name != "fixtures":
                allowed.add(entry.name)
    return allowed


def _is_constant_expr(node: ast.AST) -> bool:
    """Return True when an AST expression evaluates strictly from literal constants."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return _is_constant_expr(node.operand)
    if isinstance(node, ast.BinOp):
        return _is_constant_expr(node.left) and _is_constant_expr(node.right)
    if isinstance(node, ast.BoolOp):
        return all(_is_constant_expr(v) for v in node.values)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_constant_expr(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is None or _is_constant_expr(k)) and _is_constant_expr(v)
            for k, v in zip(node.keys, node.values)
        )
    return False


def _dotted_name(node: ast.AST) -> str | None:
    """Extract a dotted identifier chain such as 'pytest.mark.skip' or 'time.sleep'."""
    parts: list[str] = []
    cur: ast.AST | None = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _numeric_literal(node: ast.AST) -> float | None:
    """Extract a numeric float value from a positive or negated AST Constant."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        val = float(node.operand.value)
        return -val if isinstance(node.op, ast.USub) else val
    return None


def _is_pytest_raises_call(node: ast.AST, raises_aliases: set[str]) -> bool:
    """Return True if node is a call to pytest.raises(...) or an imported raises(...) alias."""
    if not isinstance(node, ast.Call):
        return False
    dotted = _dotted_name(node.func)
    if dotted is None:
        return False
    return dotted == "pytest.raises" or dotted in raises_aliases


def _check_skip_xfail_expr(
    node: ast.AST,
    pytest_aliases: set[str],
    mark_aliases: set[str],
    direct_skip_aliases: set[str],
) -> str | None:
    """Return a problem description if an expression invokes pytest skip/skipif/xfail."""
    target = node.func if isinstance(node, ast.Call) else node
    dotted = _dotted_name(target)
    if dotted is None:
        return None

    parts = dotted.split(".")
    if len(parts) == 1 and parts[0] in direct_skip_aliases:
        return f"Uses banned pytest.{parts[0]}"
    if len(parts) == 2 and parts[0] in pytest_aliases and parts[1] in _SKIP_XFAIL_MARKERS:
        return f"Uses banned pytest.{parts[1]}"
    if len(parts) == 2 and parts[0] in mark_aliases and parts[1] in _SKIP_XFAIL_MARKERS:
        return f"Uses banned pytest.mark.{parts[1]}"
    if len(parts) == 3 and parts[0] in pytest_aliases and parts[1] == "mark" and parts[2] in _SKIP_XFAIL_MARKERS:
        return f"Uses banned pytest.mark.{parts[2]}"
    return None


def _audit_single_test_file(
    fpath: Path,
    rel_posix: str,
    allowed_local: set[str],
) -> list[dict]:
    """Run all static quality, determinism, and isolation checks on one test_*.py file."""
    problems: list[dict] = []

    def _add(test_name: str, problem: str) -> None:
        entry = {"file": rel_posix, "test": test_name, "problem": problem}
        if entry not in problems:
            problems.append(entry)

    try:
        source = fpath.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel_posix)
    except (SyntaxError, UnicodeDecodeError, OSError) as exc:
        detail = (
            f"SyntaxError at line {exc.lineno}: {exc.msg}"
            if isinstance(exc, SyntaxError)
            else f"{type(exc).__name__}: {exc}"
        )
        _add("<module>", detail)
        return problems

    pytest_aliases = {"pytest"}
    mark_aliases: set[str] = set()
    direct_skip_aliases: set[str] = set()
    raises_aliases: set[str] = set()
    time_aliases: set[str] = set()
    sleep_aliases: set[str] = set()
    banned_aliases: dict[str, str] = {}

    # Pass 1: inspect all imports across the module.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod_name = alias.name
                root_mod = mod_name.split(".", 1)[0]
                bound = alias.asname or root_mod
                if root_mod in _BANNED_NETWORK_MODULES:
                    banned_aliases[bound] = mod_name
                    _add("<module>", f"Uses banned network module '{mod_name}'")
                elif root_mod not in sys.stdlib_module_names and root_mod not in allowed_local:
                    _add("<module>", f"Imports disallowed third-party module '{mod_name}'")

                if root_mod == "pytest":
                    pytest_aliases.add(bound)
                elif root_mod == "time":
                    time_aliases.add(bound)

        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                # Relative imports stay inside tests/; still block banned names if any.
                if node.module and node.module.split(".", 1)[0] in _BANNED_NETWORK_MODULES:
                    _add("<module>", f"Uses banned network module '{node.module}'")
                continue

            mod_name = node.module or ""
            root_mod = mod_name.split(".", 1)[0] if mod_name else ""
            if root_mod in _BANNED_NETWORK_MODULES:
                for alias in node.names:
                    banned_aliases[alias.asname or alias.name] = mod_name
                _add("<module>", f"Uses banned network module '{mod_name}'")
            elif root_mod and root_mod not in sys.stdlib_module_names and root_mod not in allowed_local:
                _add("<module>", f"Imports disallowed third-party module '{mod_name}'")

            if mod_name == "pytest":
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if alias.name == "mark":
                        mark_aliases.add(bound)
                    elif alias.name in _SKIP_XFAIL_MARKERS:
                        direct_skip_aliases.add(bound)
                    elif alias.name == "raises":
                        raises_aliases.add(bound)
            elif mod_name == "pytest.mark":
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if alias.name in _SKIP_XFAIL_MARKERS:
                        direct_skip_aliases.add(bound)
            elif mod_name == "time":
                for alias in node.names:
                    if alias.name == "sleep":
                        sleep_aliases.add(alias.asname or alias.name)

    def _scan_common_violations(scope_node: ast.AST, scope_label: str, *, skip_nested_tests: bool) -> None:
        """Check skip/xfail, sleep > 1s, and dynamic network usage within a scope."""
        stack: list[ast.AST] = [scope_node]
        while stack:
            cur = stack.pop()
            if cur is not scope_node and skip_nested_tests:
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)) and cur.name.startswith("test"):
                    continue
                if isinstance(cur, ast.ClassDef) and cur.name.startswith("Test"):
                    continue

            # Check decorators on functions/classes.
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for dec in cur.decorator_list:
                    skip_prob = _check_skip_xfail_expr(
                        dec, pytest_aliases, mark_aliases, direct_skip_aliases
                    )
                    if skip_prob:
                        _add(scope_label, skip_prob)

            if isinstance(cur, ast.Call):
                skip_prob = _check_skip_xfail_expr(
                    cur, pytest_aliases, mark_aliases, direct_skip_aliases
                )
                if skip_prob:
                    _add(scope_label, skip_prob)

                dotted = _dotted_name(cur.func)
                if dotted is not None:
                    # Check time.sleep(> 1)
                    is_sleep = (
                        dotted in sleep_aliases
                        or (
                            "." in dotted
                            and dotted.rsplit(".", 1)[0] in (time_aliases | {"time"})
                            and dotted.rsplit(".", 1)[1] == "sleep"
                        )
                    )
                    if is_sleep:
                        dur: float | None = None
                        if cur.args:
                            dur = _numeric_literal(cur.args[0])
                        else:
                            for kw in cur.keywords:
                                if kw.arg in ("secs", "seconds", None):
                                    dur = _numeric_literal(kw.value)
                                    break
                        if dur is not None and dur > 1.0:
                            _add(scope_label, f"Calls time.sleep({dur}) exceeding 1s limit")

                    # Check __import__("socket") / importlib.import_module("urllib.request")
                    if dotted in ("__import__", "importlib.import_module") and cur.args:
                        arg0 = cur.args[0]
                        if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                            dyn_root = arg0.value.split(".", 1)[0]
                            if dyn_root in _BANNED_NETWORK_MODULES:
                                _add(scope_label, f"Dynamically imports banned network module '{arg0.value}'")
                            elif dyn_root not in sys.stdlib_module_names and dyn_root not in allowed_local:
                                _add(scope_label, f"Dynamically imports third-party module '{arg0.value}'")

                    # Check usage of socket/urllib/requests names even without direct top-level import
                    root_ref = dotted.split(".", 1)[0]
                    if root_ref in banned_aliases:
                        _add(scope_label, f"Uses banned network module '{banned_aliases[root_ref]}'")

            # Check module-level pytestmark = pytest.mark.skip...
            if isinstance(cur, ast.Assign):
                for tgt in cur.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "pytestmark":
                        vals = cur.value.elts if isinstance(cur.value, (ast.List, ast.Tuple)) else [cur.value]
                        for val in vals:
                            skip_prob = _check_skip_xfail_expr(
                                val, pytest_aliases, mark_aliases, direct_skip_aliases
                            )
                            if skip_prob:
                                _add(scope_label, skip_prob)

            stack.extend(reversed(list(ast.iter_child_nodes(cur))))

    def _audit_test_function(fn_node: ast.FunctionDef | ast.AsyncFunctionDef, test_label: str) -> None:
        """Audit a single test function or method for assertions, tautologies, and bare excepts."""
        _scan_common_violations(fn_node, test_label, skip_nested_tests=False)

        has_assert = False
        has_pytest_raises = False

        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.Assert):
                has_assert = True
                expr = sub.test
                if _is_constant_expr(expr):
                    _add(test_label, f"Tautological or constant assertion: assert {ast.unparse(expr)}")
                elif isinstance(expr, ast.Compare):
                    operands = [expr.left, *expr.comparators]
                    if all(_is_constant_expr(op) for op in operands):
                        _add(test_label, f"Constant comparison assertion: assert {ast.unparse(expr)}")
                    elif (
                        len(expr.ops) == 1
                        and len(expr.comparators) == 1
                        and isinstance(expr.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
                        and ast.dump(expr.left) == ast.dump(expr.comparators[0])
                    ):
                        _add(test_label, f"Self-comparison tautology: assert {ast.unparse(expr)}")

            elif _is_pytest_raises_call(sub, raises_aliases):
                has_pytest_raises = True

            elif isinstance(sub, ast.ExceptHandler):
                if sub.type is None:
                    has_reraise = any(isinstance(inner, ast.Raise) for inner in ast.walk(sub))
                    if not has_reraise:
                        _add(test_label, "Bare 'except:' clause swallows exceptions inside test")

        if not has_assert and not has_pytest_raises:
            _add(test_label, "Test contains neither an 'assert' statement nor 'pytest.raises'")

    # Scan module-level / helper code outside test functions and Test* classes.
    _scan_common_violations(tree, "<module>", skip_nested_tests=True)

    # Scan top-level test* functions and Test* class methods.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            _audit_test_function(node, node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            _scan_common_violations(node, node.name, skip_nested_tests=True)
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test"):
                    _audit_test_function(member, f"{node.name}::{member.name}")

    return problems


def audit_tests(project_dir: Path) -> list[dict]:
    """AST-scan ``tests/test_*.py`` inside ``project_dir`` for banned patterns and weak tests.

    Flags:
        - Tests without ``assert`` and without ``pytest.raises``
        - ``assert True``, constant assertions, and ``assert x == x`` self-comparisons
        - ``pytest.skip``, ``skipif``, and ``xfail`` usage
        - Imports of non-stdlib modules other than ``pytest`` and the generated package
        - ``socket``, ``urllib``, or ``requests`` network usage
        - ``time.sleep`` calls exceeding 1 second
        - Bare ``except:`` blocks swallowing exceptions inside tests

    Args:
        project_dir: Root directory of the generated project (``runs/<id>/project``).

    Returns:
        List of ``{"file": "<project-rel-path>", "test": "<test-or-module>", "problem": "..."}``
        dictionaries. Empty if all test files pass static inspection.
    """
    tests_dir = project_dir / "tests"
    if not tests_dir.is_dir():
        return []

    allowed_local = _discover_local_modules(project_dir)
    test_files: list[Path] = []
    for root, dirs, files in os.walk(tests_dir):
        dirs[:] = sorted(d for d in dirs if d not in _CACHE_DIRS)
        for fname in sorted(files):
            if fname.startswith("test_") and fname.endswith(".py"):
                test_files.append(Path(root) / fname)

    test_files.sort(key=lambda p: p.relative_to(project_dir).as_posix())
    all_problems: list[dict] = []
    for fpath in test_files:
        rel_posix = fpath.relative_to(project_dir).as_posix()
        all_problems.extend(_audit_single_test_file(fpath, rel_posix, allowed_local))

    return all_problems
