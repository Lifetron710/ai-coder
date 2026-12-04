# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/code_inspect.py — Inspect source contracts and generated pytest suites.
"""Read generated Python with the AST, without importing or running the project."""

from __future__ import annotations

import ast
import sys
from collections.abc import Collection
from pathlib import Path

from .plan_schema import GENERATED_RUNTIME_DEPENDENCIES
from .run_store import safe_join

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_NETWORK = {"requests", "socket", "urllib"}
_OFFLINE_URL_MODULES = {"urllib.error", "urllib.parse"}
_SKIPS = {"pytest.skip", "pytest.xfail", "pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail"}


def _function_item(module: str, node: ast.FunctionDef | ast.AsyncFunctionDef, owner: str) -> dict:
    """Rebuild a function declaration with defaults, positional markers, and annotations."""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    signature = f"{prefix} {node.name}({ast.unparse(node.args)})"
    if node.returns is not None:
        signature += " -> " + ast.unparse(node.returns)
    return {"module": module, "name": owner + node.name,
            "kind": "method" if owner else "function", "signature": signature}


def extract_public_interface(project_dir: Path, package: str) -> list[dict]:
    """Return public declarations and per-file parsing errors under the plan's package."""
    items = []
    for file in sorted(safe_join(project_dir, package).rglob("*.py")):
        module = file.relative_to(project_dir.resolve()).as_posix()
        try:
            source = safe_join(project_dir, module).read_text(encoding="utf-8-sig")
            tree = ast.parse(source, filename=module)
        except (SyntaxError, UnicodeError, ValueError, OSError) as exc:
            items.append({"module": module, "error": str(exc)})
            continue
        for node in tree.body:
            if isinstance(node, _FUNCTION) and not node.name.startswith("_"):
                items.append(_function_item(module, node, ""))
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                bases = ", ".join(ast.unparse(arg) for arg in (*node.bases, *node.keywords))
                signature = f"class {node.name}" + (f"({bases})" if bases else "")
                items.append({"module": module, "name": node.name, "kind": "class",
                              "signature": signature})
                items.extend(_function_item(module, method, node.name + ".") for method in node.body
                             if isinstance(method, _FUNCTION) and not method.name.startswith("_"))
    return items


def _parameter_names(signature: str) -> list[str]:
    """Extract ordered parameter names while ignoring differences in annotations/defaults."""
    node = ast.parse(signature.strip().rstrip(":") + ": pass").body[0]
    if not isinstance(node, _FUNCTION):
        return []
    args = node.args
    return [arg.arg for arg in (*args.posonlyargs, *args.args, args.vararg,
                                 *args.kwonlyargs, args.kwarg) if arg is not None]


def interface_drift(plan: dict, implemented: list[dict]) -> list[str]:
    """Compare plan entries to their module and class, reporting missing or renamed APIs."""
    drift = []
    for expected in plan.get("public_interface", []):
        module, name, kind = expected["module"], expected["name"], expected["kind"]
        candidates = [item for item in implemented if item.get("module") == module
                      and item.get("kind") == kind
                      and (item["name"] == name or
                           (kind == "method" and item["name"].rsplit(".", 1)[-1] == name))]
        label = f"{module}::{name}"
        if len(candidates) != 1:
            drift.append(f"{label}: {'missing' if not candidates else 'ambiguous class owner'}")
            continue
        try:
            planned = _parameter_names(expected["signature"])
            actual = _parameter_names(candidates[0]["signature"])
        except SyntaxError:
            drift.append(f"{label}: could not parse signature {expected['signature']!r}")
            continue
        if planned != actual:
            drift.append(f"{label}: expected parameters {planned}, implemented {actual}")
    return drift


def _qualified(node: ast.AST, aliases: dict[str, str]) -> str:
    """Resolve simple dotted names through import and from-import aliases."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return _qualified(node.value, aliases) + "." + node.attr
    return ""


def _network_module(name: str) -> bool:
    """Distinguish network packages from urllib's URL and exception helpers."""
    parts = name.split(".", 2)
    return parts[0] in _NETWORK and ".".join(parts[:2]) not in _OFFLINE_URL_MODULES


def _constant_check(expr: ast.expr) -> bool:
    """Recognize assertions on literals and equality of the same variable/expression."""
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and isinstance(expr.ops[0], ast.Eq):
        if (isinstance(expr.left, (ast.Name, ast.Attribute, ast.Subscript)) and
                ast.dump(expr.left) == ast.dump(expr.comparators[0])):
            return True
    # No variable, call, attribute or subscript feeds this literal-only expression.
    return all(isinstance(node, (ast.Constant, ast.List, ast.Set, ast.Tuple, ast.Dict,
                                  ast.Compare, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Load,
                                  ast.boolop, ast.operator, ast.unaryop, ast.cmpop))
               for node in ast.walk(expr))


def local_test_modules(paths: Collection[str]) -> set[str]:
    modules = set()
    for path in paths:
        file = Path(path)
        if file.suffix != ".py" or file.parts[:1] != ("tests",):
            continue
        names = file.with_suffix("").parts
        if names[-1] == "__init__":
            names = names[:-1]
        modules.add(".".join(names))
        if len(names) == 2:
            modules.add(names[-1])
    if modules:
        modules.add("tests")
    return modules


def audit_test_source(file: str, source: str, packages: set[str], *,
                      dependencies: Collection[str] = (),
                      local_modules: Collection[str] = ()) -> list[dict]:
    """Audit one in-memory module so an edit can be screened before its MCP write."""
    allowed_imports = sys.stdlib_module_names | {"pytest"} | packages
    allowed_imports |= {name for name in GENERATED_RUNTIME_DEPENDENCIES if name in dependencies}
    problems: list[dict] = []
    try:
        tree = ast.parse(source, filename=file)
        # Parsing alone accepts scope errors such as a module-level return.
        compile(tree, file, "exec", dont_inherit=True)
    except (SyntaxError, ValueError) as exc:
        return [{"file": file, "test": "", "problem": f"Syntax error: {exc}"}]
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                root = name.name.split(".")[0]
                aliases[name.asname or root] = name.name if name.asname else root
        elif isinstance(node, ast.ImportFrom) and node.module:
            for name in node.names:
                aliases[name.asname or name.name] = f"{node.module}.{name.name}"

    def report(test: str, problem: str) -> None:
        """Keep one actionable finding per rule and test."""
        entry = {"file": file, "test": test, "problem": problem}
        if entry not in problems:
            problems.append(entry)

    def scan(node: ast.AST, test: str, class_name: str, in_function: bool) -> bool:
        """Track evidence within the collected function, excluding assertions in helpers."""
        if isinstance(node, _FUNCTION):
            collected = (not in_function and node.name.startswith("test") and
                         (not class_name or class_name.startswith("Test")))
            name = (f"{class_name}." if class_name else "") + node.name if collected else ""
            checks = [scan(child, name, class_name, True) for child in ast.iter_child_nodes(node)]
            if collected and not any(checks):
                report(name, "Test has no assert or pytest.raises")
            return False
        if isinstance(node, ast.ClassDef):
            for child in ast.iter_child_nodes(node):
                scan(child, test, node.name, in_function)
            return False
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            sources = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""] if not node.level else [])
            if sources == ["urllib"] and isinstance(node, ast.ImportFrom):
                sources = [f"urllib.{alias.name}" for alias in node.names]
            for source_module in sources:
                root = source_module.split(".")[0]
                if root not in allowed_imports and source_module not in local_modules:
                    report(test, f"Unexpected third-party import: {root}")
                if _network_module(source_module):
                    report(test, f"Network module: {root}")
        if isinstance(node, (ast.Attribute, ast.Name)):
            name = _qualified(node, aliases)
            if name in _SKIPS:
                report(test, f"Disallowed skip/xfail: {name}")
            if name.startswith("urllib.") and _network_module(name):
                report(test, "Network module: urllib")
        check = isinstance(node, ast.Assert)
        if check and _constant_check(node.test):
            report(test, "Constant or tautological assert")
        if isinstance(node, ast.Call):
            name = _qualified(node.func, aliases)
            check = name == "pytest.raises"
            if name == "time.sleep" and node.args:
                delay = node.args[0]
                if isinstance(delay, ast.Constant) and isinstance(delay.value, (float, int)) and delay.value > 1:
                    report(test, "time.sleep exceeds one second")
        if test and isinstance(node, ast.ExceptHandler) and node.type is None:
            if not any(isinstance(stmt, ast.Raise) for stmt in node.body):
                report(test, "Swallowed exception in bare except")
        for child in ast.iter_child_nodes(node):
            if scan(child, test, class_name, in_function):
                check = True
        return check

    scan(tree, "", "", False)
    return problems


def audit_tests(project_dir: Path, *, dependencies: Collection[str] = ()) -> list[dict]:
    """Inspect pytest files and their fixtures, returning file, test and reason per finding."""
    root = project_dir.resolve()
    packages = {path.parent.name for path in root.glob("*/__init__.py") if path.parent.name != "tests"}
    tests = safe_join(root, "tests")
    problems = []
    files = sorted(path.relative_to(root).as_posix() for path in tests.rglob("*.py"))
    local_modules = local_test_modules(files)
    for rel in files:
        try:
            source = safe_join(root, rel).read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as exc:
            problems.append({"file": rel, "test": "", "problem": str(exc)})
            continue
        problems.extend(audit_test_source(rel, source, packages, dependencies=dependencies,
                                          local_modules=local_modules))
    return problems
