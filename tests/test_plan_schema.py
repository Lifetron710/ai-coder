# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_plan_schema.py — Unit tests for build_plan.json validation and utilities.
"""Offline unit tests for ai_coder.plan_schema."""

from __future__ import annotations

from copy import deepcopy

import pytest

from ai_coder.plan_schema import (
    file_owner,
    render_build_plan_md,
    required_files,
    task_waves,
    validate_build_plan,
)


def make_valid_plan() -> dict:
    """Build a complete, valid 4-task Daily Digest build plan fixture."""
    return {
        "project_name": "Daily Digest",
        "package": "daily_digest",
        "summary": "Curates and summarizes top news articles based on user category preferences.",
        "requirements": [
            {
                "id": "REQ-01",
                "text": "Filter news articles by user-selected categories.",
                "source_quote": "Users can customize their preferences and receive a concise digest of the latest news in their chosen categories.",
                "priority": "must",
            },
            {
                "id": "REQ-02",
                "text": "Limit digest output to the top N most important articles.",
                "source_quote": "provides users with a curated summary of the most important news stories of the day.",
                "priority": "must",
            },
            {
                "id": "REQ-03",
                "text": "Support formatting the digest as readable plain text.",
                "source_quote": "receive a concise digest of the latest news",
                "priority": "should",
            },
        ],
        "assumptions": [
            {
                "id": "ASM-01",
                "text": "Default digest limit is 5 articles when unspecified.",
                "req_ids": ["REQ-02"],
            }
        ],
        "edge_cases": [
            {
                "id": "EDGE-01",
                "text": "Limit is less than 1.",
                "expected_behavior": "Raise ValueError.",
                "req_ids": ["REQ-02"],
            }
        ],
        "io_formats": [
            {
                "name": "Article",
                "description": "Normalized news article dictionary.",
                "example": '{"title": "Headline", "category": "tech", "score": 9.5}',
            }
        ],
        "public_interface": [
            {
                "module": "daily_digest/models.py",
                "name": "Article",
                "kind": "class",
                "signature": "class Article:",
                "behavior": "Represents a single news story.",
                "raises": [],
                "req_ids": ["REQ-01"],
            },
            {
                "module": "daily_digest/core.py",
                "name": "build_digest",
                "kind": "function",
                "signature": "def build_digest(articles: list[dict], prefs: dict, limit: int = 5) -> dict:",
                "behavior": "Filters, ranks, and truncates articles.",
                "raises": ["ValueError: when limit < 1"],
                "req_ids": ["REQ-01", "REQ-02"],
            },
            {
                "module": "daily_digest/formatter.py",
                "name": "format_digest",
                "kind": "function",
                "signature": "def format_digest(digest: dict) -> str:",
                "behavior": "Formats a digest dictionary as concise text.",
                "raises": [],
                "req_ids": ["REQ-03"],
            },
        ],
        "external_services": [
            {
                "name": "news feed",
                "fixture": "fixtures/sample_articles.json",
                "live_strategy": "urllib, launch command only",
            }
        ],
        "entry_point": {
            "module": "daily_digest/__main__.py",
            "launch_command": "python -m daily_digest --help",
        },
        "dependencies": ["pytest"],
        "tasks": [
            {
                "id": "T1",
                "title": "Data models",
                "description": "Define Article model and package init.",
                "files": ["daily_digest/__init__.py", "daily_digest/models.py"],
                "depends_on": [],
                "interface_items": ["Article"],
                "req_ids": ["REQ-01"],
                "acceptance": ["Article validates required fields."],
            },
            {
                "id": "T2",
                "title": "Core ranking engine",
                "description": "Implement filtering and ranking.",
                "files": ["daily_digest/core.py"],
                "depends_on": [],
                "interface_items": ["build_digest"],
                "req_ids": ["REQ-01", "REQ-02"],
                "acceptance": ["build_digest raises ValueError for limit < 1."],
            },
            {
                "id": "T3",
                "title": "Digest formatter",
                "description": "Implement text formatting.",
                "files": ["daily_digest/formatter.py"],
                "depends_on": [],
                "interface_items": ["format_digest"],
                "req_ids": ["REQ-03"],
                "acceptance": ["format_digest returns non-empty text."],
            },
            {
                "id": "T4",
                "title": "CLI, fixtures, example, and docs",
                "description": "Wire CLI entrypoint, fixtures, example.py, README, requirements.",
                "files": [
                    "daily_digest/__main__.py",
                    "fixtures/sample_articles.json",
                    "example.py",
                    "README.md",
                    "requirements.txt",
                ],
                "depends_on": ["T1", "T2", "T3"],
                "interface_items": [],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03"],
                "acceptance": ["example.py exits 0 using local fixtures."],
            },
        ],
        "test_strategy": {
            "target_count": 12,
            "focus": ["REQ-01 happy path", "EDGE-01 invalid limit"],
        },
    }


def test_valid_plan_passes() -> None:
    """A well-formed 4-task plan passes validation with zero errors."""
    plan = make_valid_plan()
    assert validate_build_plan(plan) == []


def test_duplicate_file_ownership_fails() -> None:
    """Assigning the same file to two tasks produces a duplicate ownership error."""
    plan = make_valid_plan()
    plan["tasks"][1]["files"].append("daily_digest/models.py")
    errors = validate_build_plan(plan)
    assert any("Duplicate file ownership" in err and "daily_digest/models.py" in err for err in errors)


def test_dependency_cycle_fails() -> None:
    """A cycle in task depends_on is rejected with a cycle diagnostic."""
    plan = make_valid_plan()
    plan["tasks"][0]["depends_on"] = ["T2"]
    plan["tasks"][1]["depends_on"] = ["T1"]
    errors = validate_build_plan(plan)
    assert any("cycle" in err.lower() for err in errors)
    with pytest.raises(ValueError, match="cycle"):
        task_waves(plan)


def test_missing_required_files_fails() -> None:
    """Omitting a required file such as example.py or a fixture fails validation."""
    plan = make_valid_plan()
    plan["tasks"][3]["files"].remove("example.py")
    plan["tasks"][3]["files"].remove("fixtures/sample_articles.json")
    errors = validate_build_plan(plan)
    assert any("Missing required files" in err and "example.py" in err for err in errors)
    assert any("fixtures/sample_articles.json" in err for err in errors)


def test_non_stdlib_dependency_fails() -> None:
    """Third-party packages outside the supported dependency list are rejected."""
    plan = make_valid_plan()
    plan["dependencies"] = ["pytest", "requests"]
    errors = validate_build_plan(plan)
    assert any("requests" in err and "dependencies" in err for err in errors)


def test_uncovered_must_requirement_fails() -> None:
    """A 'must' requirement not referenced by any task fails validation."""
    plan = make_valid_plan()
    for task in plan["tasks"]:
        task["req_ids"] = [r for r in task["req_ids"] if r != "REQ-02"]
    errors = validate_build_plan(plan)
    assert any("Uncovered 'must' requirements" in err and "REQ-02" in err for err in errors)


def test_stdlib_package_name_and_tests_path_rejected() -> None:
    """Stdlib package collisions and tasks owning tests/ files are rejected."""
    plan = make_valid_plan()
    plan["package"] = "json"
    plan["tasks"][0]["files"].append("tests/test_models.py")
    errors = validate_build_plan(plan)
    assert any("standard library" in err for err in errors)
    assert any("tests/" in err for err in errors)


def test_task_waves_order() -> None:
    """task_waves computes Kahn levels while preserving plan task order per wave."""
    plan = make_valid_plan()
    assert task_waves(plan) == [["T1", "T2", "T3"], ["T4"]]

    # Add a 3-wave chain: T1 -> T2 -> T4, with T3 independent in wave 0.
    chained = deepcopy(plan)
    chained["tasks"][1]["depends_on"] = ["T1"]
    assert task_waves(chained) == [["T1", "T3"], ["T2"], ["T4"]]


def test_file_owner_required_files_and_markdown_render() -> None:
    """file_owner, required_files, and render_build_plan_md return expected outputs."""
    plan = make_valid_plan()
    assert file_owner(plan, "daily_digest/core.py") == "T2"
    assert file_owner(plan, "does/not/exist.py") is None

    req = required_files(plan)
    assert "daily_digest/__init__.py" in req
    assert "daily_digest/__main__.py" in req
    assert "example.py" in req
    assert "README.md" in req
    assert "requirements.txt" in req
    assert "daily_digest/core.py" in req
    assert "fixtures/sample_articles.json" in req

    md = render_build_plan_md(plan)
    assert "# Build Plan: Daily Digest" in md
    assert "REQ-01" in md
    assert "ASM-01" in md
    assert "EDGE-01" in md
    assert "build_digest" in md
    assert "| 1 | T1 |" in md
    assert "| 2 | T4 |" in md


def test_case_aliases_cannot_assign_one_file_to_two_workers() -> None:
    """A plan has to produce distinct files on case-insensitive project volumes."""
    plan = make_valid_plan()
    plan["tasks"][1]["files"].append("daily_digest/MODELS.py")
    assert any("duplicate file ownership" in error.lower() for error in validate_build_plan(plan))


def test_malformed_enum_fields_are_reported_as_validation_errors() -> None:
    """Unexpected JSON shapes should trigger a model repair with field diagnostics."""
    plan = make_valid_plan()
    plan["requirements"][0]["priority"] = []
    plan["public_interface"][0]["kind"] = {}
    problems = validate_build_plan(plan)
    assert any("priority" in error for error in problems)
    assert any("kind" in error for error in problems)
