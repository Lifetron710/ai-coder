# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: scripts/smoke_e2e.py — Offline end-to-end pipeline verification using FakeTransport.
"""Run the full Coordinator + MCP + worker pool + test-fix loop offline with FakeTransport."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

# Direct script execution places scripts/ at sys.path[0]; add repository root.
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from ai_coder.agents.prompts import CODING_FIX_SYSTEM, CODING_SYSTEM, ORCHESTRATOR_SYSTEM
from ai_coder.agents.testing_prompts import TEST_WRITER_SYSTEM, TRIAGE_SYSTEM
from ai_coder.config import Settings
from ai_coder.coordinator import Coordinator
from ai_coder.events import ProgressEvent
from ai_coder.runner import run_project
from tests.fakes import FakeTransport

FAKE_BANNER = "FAKE MODEL — for pipeline verification only, never use for demo/report numbers"
FAKE_MODEL_ID = "fake-model"

_SAMPLE_BRIEF = """===== FILE: smoke_daily_digest.md =====
# Daily Digest Smoke Specification

- REQ-01: Filter articles by user-selected categories (case-insensitive) and require at least one category.
- REQ-02: Rank matching articles by numeric score descending (ties broken by id ascending) and cap output to limit (1..10); raise ValueError when limit < 1 or limit > 10.
- REQ-03: Deduplicate articles sharing the same canonical URL, retaining the highest-scored entry.
- REQ-04: Render a plain-text digest listing ranked titles, or return 'No stories matched your preferences.' when zero stories match.
"""


def _build_smoke_plan() -> dict[str, Any]:
    """Construct a schema-valid build_plan.json with 3 parallel coding tasks + 1 integration task."""
    return {
        "project_name": "Daily Digest Smoke",
        "package": "daily_digest",
        "summary": (
            "Curates and formats a deterministic daily news digest from local JSON fixtures "
            "filtered by category, deduplicated by URL, and ranked by importance score."
        ),
        "requirements": [
            {
                "id": "REQ-01",
                "text": "Filter articles by user-selected categories (case-insensitive) and raise ValueError if categories is empty.",
                "source_quote": "Filter articles by user-selected categories (case-insensitive) and require at least one category.",
                "priority": "must",
            },
            {
                "id": "REQ-02",
                "text": "Rank matching articles by score descending (tie-break by id ascending) and return at most limit items; raise ValueError when limit < 1 or limit > 10.",
                "source_quote": "Rank matching articles by numeric score descending (ties broken by id ascending) and cap output to limit (1..10); raise ValueError when limit < 1 or limit > 10.",
                "priority": "must",
            },
            {
                "id": "REQ-03",
                "text": "Deduplicate articles with identical normalized URLs, keeping the highest-scoring copy.",
                "source_quote": "Deduplicate articles sharing the same canonical URL, retaining the highest-scored entry.",
                "priority": "must",
            },
            {
                "id": "REQ-04",
                "text": "Format ranked digest items as numbered lines or 'No stories matched your preferences.' when empty.",
                "source_quote": "Render a plain-text digest listing ranked titles, or return 'No stories matched your preferences.' when zero stories match.",
                "priority": "must",
            },
        ],
        "assumptions": [
            {
                "id": "ASM-01",
                "text": "URLs are compared after stripping leading/trailing whitespace.",
                "req_ids": ["REQ-03"],
            }
        ],
        "edge_cases": [
            {
                "id": "EDGE-01",
                "text": "Empty category list supplied to build_digest.",
                "expected_behavior": "Raise ValueError.",
                "req_ids": ["REQ-01"],
            },
            {
                "id": "EDGE-02",
                "text": "limit < 1 or limit > 10 passed to build_digest.",
                "expected_behavior": "Raise ValueError.",
                "req_ids": ["REQ-02"],
            },
        ],
        "io_formats": [
            {
                "name": "ArticleDict",
                "description": "Dictionary with id, title, category, url, score, summary.",
                "example": '{"id": "a1", "title": "Mars Rover", "category": "science", "url": "https://example.org/a1", "score": 9.2, "summary": "New sample."}',
            }
        ],
        "public_interface": [
            {
                "module": "daily_digest/models.py",
                "name": "normalize_article",
                "kind": "function",
                "signature": "def normalize_article(raw: dict) -> dict",
                "behavior": "Validate and normalize an article dict (lowercased category, stripped url, float score).",
                "raises": ["ValueError: when required fields id, title, category, or url are missing/blank"],
                "req_ids": ["REQ-01", "REQ-03"],
            },
            {
                "module": "daily_digest/core.py",
                "name": "build_digest",
                "kind": "function",
                "signature": "def build_digest(articles: list[dict], categories: list[str], limit: int = 5) -> list[dict]",
                "behavior": "Filter normalized articles by category, deduplicate URLs keeping max score, sort by (-score, id), and slice to limit.",
                "raises": ["ValueError: when categories is empty or limit not in 1..10"],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03"],
            },
            {
                "module": "daily_digest/formatter.py",
                "name": "format_digest",
                "kind": "function",
                "signature": "def format_digest(entries: list[dict]) -> str",
                "behavior": "Render numbered digest lines or 'No stories matched your preferences.' when entries is empty.",
                "raises": [],
                "req_ids": ["REQ-04"],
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
                "title": "Article model normalization and package exports",
                "description": "Implement normalize_article and package __init__.py.",
                "files": ["daily_digest/__init__.py", "daily_digest/models.py"],
                "depends_on": [],
                "interface_items": ["normalize_article"],
                "req_ids": ["REQ-01", "REQ-03"],
                "acceptance": ["Validates required fields and normalizes category/url/score."],
            },
            {
                "id": "T2",
                "title": "Core digest filtering, deduplication, and ranking",
                "description": "Implement build_digest in daily_digest/core.py.",
                "files": ["daily_digest/core.py"],
                "depends_on": [],
                "interface_items": ["build_digest"],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03"],
                "acceptance": ["Filters by category, deduplicates URLs, sorts descending by score, enforces limit 1..10."],
            },
            {
                "id": "T3",
                "title": "Digest plain-text formatter",
                "description": "Implement format_digest in daily_digest/formatter.py.",
                "files": ["daily_digest/formatter.py"],
                "depends_on": [],
                "interface_items": ["format_digest"],
                "req_ids": ["REQ-04"],
                "acceptance": ["Formats ranked stories or returns empty-result message."],
            },
            {
                "id": "T4",
                "title": "CLI entry point, offline fixture, runnable example, and project docs",
                "description": "Wire __main__.py, sample_articles.json, example.py, README.md, and requirements.txt.",
                "files": [
                    "daily_digest/__main__.py",
                    "fixtures/sample_articles.json",
                    "example.py",
                    "README.md",
                    "requirements.txt",
                ],
                "depends_on": ["T1", "T2", "T3"],
                "interface_items": [],
                "req_ids": ["REQ-01", "REQ-02", "REQ-03", "REQ-04"],
                "acceptance": ["python example.py runs deterministically from fixtures and exits 0."],
            },
        ],
        "test_strategy": {
            "target_count": 12,
            "focus": [
                "REQ-01 category filtering and empty-category validation",
                "REQ-02 score ranking, tie-breaking, and limit bounds",
                "REQ-03 URL deduplication",
                "REQ-04 formatted output and empty digest message",
            ],
        },
    }


_MODELS_PY = '''# Generated by SWE 119 AI Coder (run smoke, task T1, coding_agent_1)
"""Data normalization utilities for Daily Digest."""

from __future__ import annotations


def normalize_article(raw: dict) -> dict:
    """Validate and normalize a raw article mapping."""
    if not isinstance(raw, dict):
        raise ValueError("Article must be a dictionary.")
    for key in ("id", "title", "category", "url"):
        val = raw.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Missing or empty article field: {key}")
    score = float(raw.get("score", 0.0))
    return {
        "id": raw["id"].strip(),
        "title": raw["title"].strip(),
        "category": raw["category"].strip().lower(),
        "url": raw["url"].strip(),
        "score": score,
        "summary": str(raw.get("summary") or "").strip(),
    }
'''

_INIT_PY = '''# Generated by SWE 119 AI Coder (run smoke, task T1, coding_agent_1)
"""Daily Digest package."""

from .core import build_digest
from .formatter import format_digest
from .models import normalize_article

__all__ = ["build_digest", "format_digest", "normalize_article"]
'''

# Initial T2 implementation contains two deliberate APP_BUG defects:
#   1. Sorts ascending by score instead of descending (-score, id).
#   2. Forgets to raise ValueError when limit > 10.
# Together with 1 deliberate TEST_BUG in the initial 12-test suite, Attempt 0 yields
# 9/12 passing (75% < 80%), triggering exactly 1 triage round + 1 coding fix!
_CORE_PY_BUGGY = '''# Generated by SWE 119 AI Coder (run smoke, task T2, coding_agent_2)
"""Core filtering, URL deduplication, and ranking logic."""

from __future__ import annotations

from .models import normalize_article


def build_digest(articles: list[dict], categories: list[str], limit: int = 5) -> list[dict]:
    """Filter articles by category, deduplicate URLs, and return ranked top stories."""
    wanted = {c.strip().lower() for c in categories if isinstance(c, str) and c.strip()}
    if not wanted:
        raise ValueError("At least one category must be selected.")
    if limit < 1:
        raise ValueError("limit must be at least 1.")

    best_by_url: dict[str, dict] = {}
    for raw in articles:
        item = normalize_article(raw)
        if item["category"] not in wanted:
            continue
        existing = best_by_url.get(item["url"])
        if existing is None or item["score"] > existing["score"]:
            best_by_url[item["url"]] = item

    # Deliberate initial bug: sorts ascending by score instead of descending (-score, id).
    ranked = sorted(best_by_url.values(), key=lambda x: (x["score"], x["id"]))
    return ranked[:limit]
'''

_CORE_PY_FIXED = '''# Generated by SWE 119 AI Coder (run smoke, task T2, coding_agent_1)
"""Core filtering, URL deduplication, and ranking logic."""

from __future__ import annotations

from .models import normalize_article


def build_digest(articles: list[dict], categories: list[str], limit: int = 5) -> list[dict]:
    """Filter articles by category, deduplicate URLs, and return ranked top stories."""
    wanted = {c.strip().lower() for c in categories if isinstance(c, str) and c.strip()}
    if not wanted:
        raise ValueError("At least one category must be selected.")
    if limit < 1 or limit > 10:
        raise ValueError("limit must be between 1 and 10 inclusive.")

    best_by_url: dict[str, dict] = {}
    for raw in articles:
        item = normalize_article(raw)
        if item["category"] not in wanted:
            continue
        existing = best_by_url.get(item["url"])
        if existing is None or item["score"] > existing["score"] or (
            item["score"] == existing["score"] and item["id"] < existing["id"]
        ):
            best_by_url[item["url"]] = item

    ranked = sorted(best_by_url.values(), key=lambda x: (-x["score"], x["id"]))
    return ranked[:limit]
'''

_FORMATTER_PY = '''# Generated by SWE 119 AI Coder (run smoke, task T3, coding_agent_3)
"""Plain-text digest rendering."""

from __future__ import annotations


def format_digest(entries: list[dict]) -> str:
    """Format ranked digest stories or return an empty-state message."""
    if not entries:
        return "No stories matched your preferences."
    lines = []
    for idx, item in enumerate(entries, start=1):
        summary = item.get("summary") or ""
        suffix = f" — {summary}" if summary else ""
        lines.append(
            f"{idx}. [{item['category'].upper()}] {item['title']} "
            f"(score={item['score']:.1f}){suffix} <{item['url']}>"
        )
    return "\\n".join(lines)
'''

_MAIN_PY = '''# Generated by SWE 119 AI Coder (run smoke, task T4, coding_agent_1)
"""Command-line entry point for Daily Digest."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .core import build_digest
from .formatter import format_digest


def main(argv: list[str] | None = None) -> int:
    """Parse CLI options and print a curated digest from a fixture or live JSON file."""
    parser = argparse.ArgumentParser(prog="daily_digest", description="Curate a daily news digest.")
    parser.add_argument("--input", type=Path, default=Path("fixtures/sample_articles.json"))
    parser.add_argument("--category", action="append", dest="categories", default=None)
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args(argv)

    articles = json.loads(args.input.read_text(encoding="utf-8"))
    cats = args.categories or ["science", "technology"]
    digest = build_digest(articles, cats, limit=args.limit)
    print(format_digest(digest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

_SAMPLE_FIXTURE_JSON = json.dumps(
    [
        {
            "id": "art-1",
            "title": "Voyager 1 Nears One Light-Day Milestone",
            "category": "science",
            "url": "https://example.org/science/voyager-1",
            "score": 9.6,
            "summary": "Deep-space telemetry reaches historic distance.",
        },
        {
            "id": "art-2",
            "title": "Open-Source Compiler Cuts Build Times in Half",
            "category": "technology",
            "url": "https://example.org/tech/compiler",
            "score": 8.9,
            "summary": "Parallel incremental analysis speeds up CI.",
        },
        {
            "id": "art-3",
            "title": "Ocean Array Maps Deep Currents",
            "category": "science",
            "url": "https://example.org/science/ocean-array",
            "score": 7.8,
            "summary": "Autonomous floats report seasonal shifts.",
        },
        {
            "id": "art-4",
            "title": "Duplicate Wire Copy of Voyager 1 Story",
            "category": "science",
            "url": "https://example.org/science/voyager-1",
            "score": 6.5,
            "summary": "Shorter wire syndicate excerpt.",
        },
    ],
    indent=2,
) + "\n"

_EXAMPLE_PY = '''# Generated by SWE 119 AI Coder (run smoke, task T4, coding_agent_1)
"""Non-interactive deterministic example reading local fixture data only."""

from __future__ import annotations

import json
from pathlib import Path

from daily_digest import build_digest, format_digest


def main() -> None:
    """Load fixtures/sample_articles.json and print a sample Science & Technology digest."""
    fixture_path = Path(__file__).resolve().parent / "fixtures" / "sample_articles.json"
    articles = json.loads(fixture_path.read_text(encoding="utf-8"))
    entries = build_digest(articles, ["science", "technology"], limit=3)
    print("=== Daily Digest Example ===")
    print(format_digest(entries))


if __name__ == "__main__":
    main()
'''

_PROJECT_README_MD = """# Daily Digest Smoke Project

## Setup
```bash
python -m pip install -r requirements.txt
```

## Run Non-Interactive Example (Offline Fixtures)
```bash
python example.py
```

## Launch CLI
```bash
python -m daily_digest --category science --limit 3
```

## Run Tests
```bash
python -m pytest tests
```
"""


def _build_test_suite_source(*, fix_test_bug: bool) -> str:
    """Generate the 12-test pytest suite (with 1 deliberate TEST_BUG when fix_test_bug=False)."""
    expected_empty_msg = (
        "No stories matched your preferences."
        if fix_test_bug
        else "EMPTY_DIGEST_SENTINEL_HALLUCINATION"
    )
    return f'''# Generated by SWE 119 AI Coder (run smoke, task testing, testing_agent)
"""Deterministic 12-test suite for daily_digest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from daily_digest import build_digest, format_digest, normalize_article


def _sample_articles() -> list[dict]:
    return [
        {{"id": "s1", "title": "Alpha", "category": "Science", "url": "https://ex.org/1", "score": 7.0, "summary": "A"}},
        {{"id": "s2", "title": "Beta", "category": "Technology", "url": "https://ex.org/2", "score": 9.5, "summary": "B"}},
        {{"id": "s3", "title": "Gamma", "category": "science", "url": "https://ex.org/3", "score": 8.5, "summary": "C"}},
        {{"id": "s4", "title": "Sports Item", "category": "sports", "url": "https://ex.org/4", "score": 9.9, "summary": "D"}},
    ]


def test_01_normalize_article_lowercases_and_strips() -> None:
    """Verify REQ-01 and REQ-03 normalization of category and URL."""
    # Derivation: ' Science ' -> 'science', ' https://ex.org/a ' -> 'https://ex.org/a', score -> 4.5.
    out = normalize_article({{
        "id": " a1 ",
        "title": " Story ",
        "category": " Science ",
        "url": " https://ex.org/a ",
        "score": 4.5,
    }})
    assert out["id"] == "a1"
    assert out["category"] == "science"
    assert out["url"] == "https://ex.org/a"


def test_02_normalize_article_rejects_missing_title() -> None:
    """Verify REQ-01 input validation on missing required fields."""
    with pytest.raises(ValueError):
        normalize_article({{"id": "a1", "title": "   ", "category": "science", "url": "https://ex.org/a"}})


def test_03_filter_single_category_case_insensitive() -> None:
    """Verify REQ-01 filters only matching categories case-insensitively."""
    # Derivation: only s1 and s3 have category 'science'.
    res = build_digest(_sample_articles(), ["SCIENCE"], limit=5)
    assert {{item["id"] for item in res}} == {{"s1", "s3"}}


def test_04_empty_categories_raises_value_error() -> None:
    """Verify EDGE-01 raises ValueError when categories list has no valid entries."""
    with pytest.raises(ValueError):
        build_digest(_sample_articles(), ["   "], limit=3)


def test_05_ranking_descending_by_score() -> None:
    """Verify REQ-02 orders matching stories from highest score to lowest score."""
    # Derivation: s2 (9.5) > s3 (8.5) > s1 (7.0).
    res = build_digest(_sample_articles(), ["science", "technology"], limit=5)
    assert [item["id"] for item in res] == ["s2", "s3", "s1"]


def test_06_tie_breaker_orders_by_id_ascending() -> None:
    """Verify REQ-02 breaks equal-score ties by id ascending."""
    tied = [
        {{"id": "b_story", "title": "Second", "category": "science", "url": "https://ex.org/b", "score": 8.0}},
        {{"id": "a_story", "title": "First", "category": "science", "url": "https://ex.org/a", "score": 8.0}},
    ]
    res = build_digest(tied, ["science"], limit=5)
    assert [item["id"] for item in res] == ["a_story", "b_story"]


def test_07_limit_caps_returned_story_count() -> None:
    """Verify REQ-02 caps output length to limit."""
    res = build_digest(_sample_articles(), ["science", "technology"], limit=2)
    assert len(res) == 2


def test_08_limit_below_one_raises_value_error() -> None:
    """Verify EDGE-02 rejects limit < 1."""
    with pytest.raises(ValueError):
        build_digest(_sample_articles(), ["science"], limit=0)


def test_09_limit_above_ten_raises_value_error() -> None:
    """Verify EDGE-02 rejects limit > 10."""
    with pytest.raises(ValueError):
        build_digest(_sample_articles(), ["science"], limit=11)


def test_10_deduplicate_same_url_keeps_highest_score() -> None:
    """Verify REQ-03 collapses duplicate URLs and retains highest score."""
    dupes = [
        {{"id": "low", "title": "Wire", "category": "science", "url": "https://ex.org/same", "score": 5.0}},
        {{"id": "high", "title": "Feature", "category": "science", "url": "https://ex.org/same", "score": 9.0}},
    ]
    res = build_digest(dupes, ["science"], limit=5)
    assert len(res) == 1
    assert res[0]["id"] == "high"


def test_11_format_digest_renders_numbered_entries() -> None:
    """Verify REQ-04 formats non-empty digest entries with titles and URLs."""
    fixture_file = Path(__file__).resolve().parents[1] / "fixtures" / "sample_articles.json"
    articles = json.loads(fixture_file.read_text(encoding="utf-8"))
    entries = build_digest(articles, ["science"], limit=2)
    rendered = format_digest(entries)
    assert "1." in rendered
    assert "Voyager 1" in rendered


def test_12_format_empty_digest_message() -> None:
    """Verify REQ-04 returns exact empty-state notice when zero stories qualify."""
    assert format_digest([]) == {expected_empty_msg!r}
'''


def _build_test_plan_entries() -> list[dict[str, Any]]:
    """Build test_plan entries mapping all 12 tests to REQ/EDGE IDs."""
    return [
        {"test_id": "tests/test_digest.py::test_01_normalize_article_lowercases_and_strips", "req_ids": ["REQ-01", "REQ-03"], "derivation": "Lowercase category and strip whitespace."},
        {"test_id": "tests/test_digest.py::test_02_normalize_article_rejects_missing_title", "req_ids": ["REQ-01"], "derivation": "Blank title raises ValueError."},
        {"test_id": "tests/test_digest.py::test_03_filter_single_category_case_insensitive", "req_ids": ["REQ-01"], "derivation": "s1 and s3 match science."},
        {"test_id": "tests/test_digest.py::test_04_empty_categories_raises_value_error", "req_ids": ["REQ-01", "EDGE-01"], "derivation": "Empty categories raises ValueError."},
        {"test_id": "tests/test_digest.py::test_05_ranking_descending_by_score", "req_ids": ["REQ-02"], "derivation": "9.5 > 8.5 > 7.0."},
        {"test_id": "tests/test_digest.py::test_06_tie_breaker_orders_by_id_ascending", "req_ids": ["REQ-02"], "derivation": "Equal score 8.0 breaks tie by id."},
        {"test_id": "tests/test_digest.py::test_07_limit_caps_returned_story_count", "req_ids": ["REQ-02"], "derivation": "limit=2 returns 2 stories."},
        {"test_id": "tests/test_digest.py::test_08_limit_below_one_raises_value_error", "req_ids": ["REQ-02", "EDGE-02"], "derivation": "limit=0 raises ValueError."},
        {"test_id": "tests/test_digest.py::test_09_limit_above_ten_raises_value_error", "req_ids": ["REQ-02", "EDGE-02"], "derivation": "limit=11 raises ValueError."},
        {"test_id": "tests/test_digest.py::test_10_deduplicate_same_url_keeps_highest_score", "req_ids": ["REQ-03"], "derivation": "Duplicate URL keeps score 9.0 over 5.0."},
        {"test_id": "tests/test_digest.py::test_11_format_digest_renders_numbered_entries", "req_ids": ["REQ-04"], "derivation": "End-to-end fixture digest renders numbered lines."},
        {"test_id": "tests/test_digest.py::test_12_format_empty_digest_message", "req_ids": ["REQ-04"], "derivation": "Empty list returns 'No stories matched your preferences.'."},
    ]


def _make_smoke_router() -> tuple[FakeTransport, dict[str, int]]:
    """Create a deterministic FakeTransport router covering plan, 4 tasks, 12 tests, triage, and fix."""
    plan = _build_smoke_plan()
    stage_counts = {"orchestrator": 0, "coding_task": 0, "write_suite": 0, "triage": 0, "fix": 0}

    task_payloads: dict[str, dict[str, Any]] = {
        "T1": {
            "files": [
                {"path": "daily_digest/__init__.py", "content": _INIT_PY},
                {"path": "daily_digest/models.py", "content": _MODELS_PY},
            ],
            "notes": "Implemented T1 models and package exports.",
        },
        "T2": {
            "files": [
                {"path": "daily_digest/core.py", "content": _CORE_PY_BUGGY},
            ],
            "notes": "Implemented T2 core digest logic.",
        },
        "T3": {
            "files": [
                {"path": "daily_digest/formatter.py", "content": _FORMATTER_PY},
            ],
            "notes": "Implemented T3 formatter.",
        },
        "T4": {
            "files": [
                {"path": "daily_digest/__main__.py", "content": _MAIN_PY},
                {"path": "fixtures/sample_articles.json", "content": _SAMPLE_FIXTURE_JSON},
                {"path": "example.py", "content": _EXAMPLE_PY},
                {"path": "README.md", "content": _PROJECT_README_MD},
                {"path": "requirements.txt", "content": "pytest\n"},
            ],
            "notes": "Implemented T4 CLI, fixture, example, and project README.",
        },
    }

    def _router(system_instruction: str, prompt: str) -> str:
        if system_instruction == ORCHESTRATOR_SYSTEM:
            stage_counts["orchestrator"] += 1
            return json.dumps(plan)

        if system_instruction == CODING_SYSTEM:
            stage_counts["coding_task"] += 1
            match = re.search(r"^TASK_ID:\s*(\S+)", prompt, re.MULTILINE)
            if not match:
                raise AssertionError("Missing TASK_ID in coding prompt")
            tid = match.group(1)
            return json.dumps(task_payloads[tid])

        if system_instruction == TEST_WRITER_SYSTEM:
            stage_counts["write_suite"] += 1
            return json.dumps({
                "files": [
                    {
                        "path": "tests/test_digest.py",
                        "content": _build_test_suite_source(fix_test_bug=False),
                    }
                ],
                "test_plan": _build_test_plan_entries(),
            })

        if system_instruction == TRIAGE_SYSTEM:
            stage_counts["triage"] += 1
            id_match = re.search(
                r"REQUIRED_VERDICT_TEST_IDS \(provide exactly one verdict for each\):\s*(\[[^\n]+\])",
                prompt,
            )
            failing_ids: list[str] = json.loads(id_match.group(1)) if id_match else []
            verdicts: list[dict[str, Any]] = []
            for tid in failing_ids:
                if "test_12_" in tid:
                    verdicts.append({
                        "test_id": tid,
                        "classification": "TEST_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-04"],
                        "requirement_quote": "return 'No stories matched your preferences.' when zero stories match.",
                        "derivation": "REQ-04 specifies 'No stories matched your preferences.', not the sentinel string.",
                        "expected": "No stories matched your preferences.",
                        "actual": "Test asserted hallucinated sentinel string.",
                        "target_file": "",
                        "target_symbol": "",
                        "bug_report": "Updated test_12 assertion to match REQ-04 verbatim.",
                    })
                else:
                    verdicts.append({
                        "test_id": tid,
                        "classification": "APP_BUG",
                        "confidence": 0.95,
                        "req_ids": ["REQ-02"],
                        "requirement_quote": "Rank matching articles by numeric score descending (ties broken by id ascending) and cap output to limit (1..10); raise ValueError when limit < 1 or limit > 10.",
                        "derivation": "build_digest must sort by (-score, id) and reject limit > 10 with ValueError.",
                        "expected": "Descending score order and ValueError on limit > 10.",
                        "actual": "Sorted ascending by score and accepted limit=11.",
                        "target_file": "daily_digest/core.py",
                        "target_symbol": "build_digest",
                        "bug_report": "Sort by (-x['score'], x['id']) and raise ValueError when limit > 10.",
                    })

            return json.dumps({
                "verdicts": verdicts,
                "test_file_updates": [
                    {
                        "path": "tests/test_digest.py",
                        "content": _build_test_suite_source(fix_test_bug=True),
                    }
                ],
                "summary": "Triaged 2 APP_BUG defects in daily_digest/core.py and 1 TEST_BUG in tests/test_digest.py.",
            })

        if system_instruction == CODING_FIX_SYSTEM:
            stage_counts["fix"] += 1
            return json.dumps({
                "files": [
                    {"path": "daily_digest/core.py", "content": _CORE_PY_FIXED},
                ],
                "disputes": [],
                "notes": "Fixed descending score sort and limit > 10 validation in build_digest.",
            })

        raise AssertionError(f"Unexpected system instruction in smoke_e2e: {system_instruction[:80]!r}")

    transport = FakeTransport(_router, usage=(120, 80, 200))
    return transport, stage_counts


def main(argv: list[str] | None = None) -> int:
    """Execute the offline smoke pipeline, assert all invariants, and clean up unless --keep."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Keep the temporary runs directory on disk for manual inspection.",
    )
    args = parser.parse_args(argv)

    print("=" * 78)
    print(FAKE_BANNER)
    print(f"Model ID: {FAKE_MODEL_ID}")
    print("=" * 78)

    temp_root = Path(tempfile.mkdtemp(prefix="ai-coder-smoke-e2e-"))
    runs_dir = temp_root / "runs"

    try:
        settings = Settings(
            model_id=FAKE_MODEL_ID,
            api_keys=(
                ("student_1", "fake-key-student-1"),
                ("student_2", "fake-key-student-2"),
                ("student_3", "fake-key-student-3"),
                ("student_4", "fake-key-student-4"),
            ),
            repo_root=REPO_ROOT,
            runs_dir=runs_dir,
            min_coding_workers=2,
            max_coding_workers=3,
            min_tests=10,
            target_tests=12,
            pass_threshold=0.80,
            max_test_retries=3,
            llm_max_attempts=2,
            key_cooldown_s=1.0,
            example_timeout_s=30,
            pytest_timeout_s=60,
            mcp_timeout_s=30.0,
        )

        transport, stage_counts = _make_smoke_router()
        events_seen: list[ProgressEvent] = []

        def _progress(ev: ProgressEvent) -> None:
            events_seen.append(ev)
            print(f"  [{ev.stage}] {ev.agent} -> {ev.state}: {ev.message}")

        manifest = [
            {
                "name": "smoke_daily_digest.md",
                "type": "md",
                "chars": len(_SAMPLE_BRIEF),
                "error": None,
                "warning": None,
            }
        ]

        coordinator = Coordinator(settings, progress=_progress, transport=transport)
        result = coordinator.generate_sync(_SAMPLE_BRIEF, manifest)
        run_dir = runs_dir / result.run_id

        # 1. Assert pipeline stage counts match expected flow (plan + 4 tasks + 12 tests + 1 triage + 1 fix).
        assert stage_counts == {
            "orchestrator": 1,
            "coding_task": 4,
            "write_suite": 1,
            "triage": 1,
            "fix": 1,
        }, f"Unexpected stage call counts: {stage_counts}"

        # 2. Assert Coordinator final state is succeeded.
        assert result.state == "succeeded", (
            f"Expected state='succeeded', got {result.state!r} (message={result.message!r})"
        )

        # 3. Assert usage.json exists and has the exact required structure.
        usage_path = run_dir / "usage.json"
        assert usage_path.is_file(), "usage.json was not written"
        usage_data = json.loads(usage_path.read_text(encoding="utf-8"))
        assert set(usage_data.keys()) == {FAKE_MODEL_ID}, f"Unexpected model keys in usage.json: {usage_data}"
        model_entry = usage_data[FAKE_MODEL_ID]
        assert set(model_entry.keys()) == {"numApiCalls", "totalTokens"}, (
            f"usage.json entry keys mismatch: {model_entry}"
        )
        assert isinstance(model_entry["numApiCalls"], int) and model_entry["numApiCalls"] == 8, (
            f"Expected 8 API calls, got {model_entry}"
        )
        assert isinstance(model_entry["totalTokens"], int) and model_entry["totalTokens"] == 1600, (
            f"Expected 1600 totalTokens, got {model_entry}"
        )

        # 4. Assert key_usage.json shows >= 2 student key labels used.
        key_usage_path = run_dir / "key_usage.json"
        assert key_usage_path.is_file(), "key_usage.json was not written"
        key_usage_data = json.loads(key_usage_path.read_text(encoding="utf-8"))
        used_labels = [
            lbl for lbl, stats in key_usage_data.items()
            if isinstance(stats, dict) and stats.get("numApiCalls", 0) > 0
        ]
        assert len(used_labels) >= 2, (
            f"Expected >= 2 key labels used in key_usage.json, got {used_labels}: {key_usage_data}"
        )

        # 5. Assert execution_output.json exists.
        exec_json_path = run_dir / "execution_output.json"
        assert exec_json_path.is_file(), "execution_output.json was not created"

        # 6. Re-run run_project offline and assert exit_code == 0 and 12/12 passing.
        replay = run_project(run_dir, settings, save=False)
        assert replay.exit_code == 0, (
            f"Expected run_project exit_code == 0, got {replay.exit_code}\n"
            f"Example stderr: {replay.example.stderr}\nTests stdout: {replay.tests.stdout}"
        )
        assert replay.summary.collected == 12 and replay.summary.passed == 12, (
            f"Expected 12/12 passing on replay, got {replay.summary}"
        )

        print("-" * 78)
        print(FAKE_BANNER)
        print(f"Run ID          : {result.run_id}")
        print(f"Final state     : {result.state} (best_attempt={result.best_attempt}, pass_rate={result.pass_rate:.0%})")
        print(f"usage.json      : {json.dumps(usage_data)}")
        print(f"Keys exercised  : {', '.join(sorted(used_labels))}")
        print(f"Replay exit_code: {replay.exit_code} ({replay.summary.passed}/{replay.summary.collected} tests passed)")
        if args.keep:
            print(f"Preserved temp run directory (--keep): {run_dir}")
        print("SMOKE E2E CHECK PASSED.")
        return 0
    finally:
        if not args.keep:
            shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
