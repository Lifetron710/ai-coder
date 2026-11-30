# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/permissions.py — Define which run-relative artifacts each agent owns.
"""Portable artifact path matching and role policy for the MCP handoff."""

from __future__ import annotations

import re
from functools import lru_cache

from .run_store import validate_relative_path

ROLE_WRITE_ALLOW: dict[str, list[str]] = {
    "orchestrator": ["build_plan.json", "build_plan.md"],
    "coding": ["project/**"],
    "testing": ["project/tests/**", "reports/test_plan*.json", "reports/triage_*.json"],
}
ROLE_WRITE_DENY: dict[str, list[str]] = {
    "orchestrator": [],
    "coding": ["project/tests/**"],
    "testing": [],
}
READ_DENY: list[str] = ["**/.env*", "**/.env*/**"]


@lru_cache(maxsize=128)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a policy glob, escaping every literal to preserve filenames."""
    wildcards = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    tokens = re.findall(r"\*\*/|\*\*|\*|\?|.", pattern, re.DOTALL)
    return re.compile("".join(wildcards.get(token, re.escape(token)) for token in tokens), re.DOTALL)


def glob_match(pattern: str, path: str) -> bool:
    """Match the entire POSIX path using segment-aware wildcards.

    Examples:
        >>> glob_match("**/test_?.py", "test_a.py")
        True
        >>> glob_match("project/*.py", "project/pkg/core.py")
        False
    """
    return _compile_glob(pattern).fullmatch(path) is not None


def _valid_request(role: str, rel_path: str) -> bool:
    """Require a known server role and the same path syntax as the run store."""
    if role not in ROLE_WRITE_ALLOW:
        return False
    try:
        validate_relative_path(rel_path)
    except ValueError:
        return False
    return True


def can_write(role: str, rel_path: str) -> bool:
    """Check ownership of a run-relative artifact before touching disk.

    Examples:
        >>> can_write("testing", "reports/test_plan.json")
        True
        >>> can_write("coding", "project/tests/test_example.py")
        False
    """
    if not _valid_request(role, rel_path):
        return False
    # Also protect the directory itself, including aliases on case-insensitive disks.
    folded = rel_path.casefold()
    if any(glob_match(pattern, folded) or glob_match(pattern, folded + "/")
           for pattern in ROLE_WRITE_DENY[role]):
        return False
    return any(glob_match(pattern, rel_path) for pattern in ROLE_WRITE_ALLOW[role])


def can_read(role: str, rel_path: str) -> bool:
    """Check lexical read access; the server also validates the on-disk path.

    Examples:
        >>> can_read("coding", "brief.md")
        True
        >>> can_read("testing", "project/.env.local")
        False
        >>> can_read("coding", "../another_run/brief.md")
        False
    """
    return _valid_request(role, rel_path) and not any(
        glob_match(pattern, rel_path.casefold()) for pattern in READ_DENY
    )
