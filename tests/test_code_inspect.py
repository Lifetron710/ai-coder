# Author: Helin Yin | Student ID: 96091720
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_code_inspect.py — Exercise static contract and test-suite analysis.
"""Regression tests for extracting APIs and auditing generated pytest suites."""

from __future__ import annotations

from pathlib import Path


def test_interface_drift_respects_modules_classes_and_argument_order(tmp_path: Path) -> None:
    """Report renamed arguments and missing members without executing generated code."""
    from ai_coder.code_inspect import extract_public_interface, interface_drift

    pkg = tmp_path / "demo"
    pkg.mkdir()
    (pkg / "core.py").write_text(
        "raise RuntimeError('must never import')\n"
        "class Reader:\n"
        "    async def load(self, item: str, /, *, limit=1) -> str: ...\n"
        "    def _internal(self): ...\n"
        "def lookup(key, **kwargs): ...\n", encoding="utf-8",
    )
    (pkg / "broken.py").write_text("def f(\n", encoding="utf-8")
    items = extract_public_interface(tmp_path, "demo")
    assert any(item.get("name") == "Reader.load" and "*, limit=1" in item["signature"]
               for item in items)
    assert any(item.get("error") and item["module"] == "demo/broken.py" for item in items)
    assert all("_internal" not in item.get("name", "") for item in items)
    planned = [
        {"module": "demo/core.py", "name": "load", "kind": "method",
         "signature": "async def load(self, item, /, *, limit: int = 2)"},
        {"module": "demo/core.py", "name": "lookup", "kind": "function",
         "signature": "def lookup(value, **kwargs)"},
        {"module": "demo/core.py", "name": "absent", "kind": "function",
         "signature": "def absent()"},
    ]
    drift = interface_drift({"public_interface": planned}, items)
    assert len(drift) == 2
    assert any("lookup" in issue and "value" in issue and "key" in issue for issue in drift)
    assert any("absent" in issue for issue in drift)


def test_audit_finds_bad_tests_but_allows_valid_raises_and_reraise(tmp_path: Path) -> None:
    """Find aliases, skips, vacuity and swallowed exceptions in real test sources."""
    from ai_coder.code_inspect import audit_tests

    (tmp_path / "demo").mkdir()
    (tmp_path / "demo/__init__.py").touch()
    tests = tmp_path / "tests"
    tests.mkdir()
    source = """from pytest import raises as expecting
from pytest import mark as marks
from time import sleep as pause
from urllib.request import urlopen
import otherlib
import demo

@marks.skipif(False, reason="disabled")
def test_trivial():
    assert 1 == 1
    pause(1.5)

def test_self(x):
    assert x == x

def test_swallow():
    try:
        demo.run()
    except:
        pass

class TestValidation:
    def test_ok(self):
        with expecting(ValueError):
            try:
                demo.run()
            except:
                raise
"""
    (tests / "test_main.py").write_text(source, encoding="utf-8")
    issues = audit_tests(tmp_path)
    all_problems = str(issues).lower()
    for token in ("skip", "sleep", "assert", "except", "urllib", "otherlib"):
        assert token in all_problems
    assert any(issue["test"] == "test_self" for issue in issues)
    assert len([issue for issue in issues if issue["test"] == "test_swallow"]) == 2
    assert "test_ok" not in all_problems


def test_sdk_imports_require_a_project_dependency(tmp_path: Path) -> None:
    """Accept only declared, supported SDKs when auditing a project's tests."""
    from ai_coder.code_inspect import audit_tests

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_preview.py").write_text(
        "import mcp\nfrom streamlit.testing.v1 import AppTest\nimport otherlib\n",
        encoding="utf-8",
    )
    assert len(audit_tests(tmp_path)) == 3
    issues = audit_tests(tmp_path, dependencies=["mcp", "streamlit", "otherlib"])
    assert [issue["problem"] for issue in issues] == ["Unexpected third-party import: otherlib"]


def test_audit_accepts_offline_url_parsing_and_http_exception_fixtures() -> None:
    """Allow URL parsing and simulated HTTP errors in tests without network I/O."""
    from ai_coder.code_inspect import audit_test_source

    source = """import urllib.parse
from urllib import parse
from urllib.error import HTTPError, URLError

def test_error_fixture():
    address = urllib.parse.urlparse('https://example.com/path')
    error = HTTPError(address.geturl(), 503, 'Unavailable', None, None)
    assert isinstance(error, URLError)
    assert parse.urlparse(error.url).hostname == 'example.com'
"""
    assert audit_test_source("tests/test_url.py", source, set()) == []


def test_audit_still_rejects_urllib_network_access() -> None:
    """A safe URL helper import does not permit request or robots network operations."""
    from ai_coder.code_inspect import audit_test_source

    for source in (
        "from urllib.request import urlopen as fetch\n",
        "from urllib import request as transport\n",
        "import urllib.robotparser\n",
        "import urllib.parse\nurllib.request.urlopen('https://example.com')\n",
    ):
        problems = audit_test_source("tests/test_url.py", source, set())
        assert any(issue["problem"] == "Network module: urllib" for issue in problems)


def test_audit_resolves_local_test_helpers(tmp_path: Path) -> None:
    from ai_coder.code_inspect import audit_tests

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_text("def make_article():\n    return 'news'\n")
    (tests / "test_digest.py").write_text(
        "from tests.conftest import make_article\n"
        "from conftest import make_article as local_article\n"
        "def test_digest():\n    assert make_article() == local_article()\n"
    )
    assert audit_tests(tmp_path) == []

    helper = tests / "local_helper.py"
    helper.write_text("import socket\n")
    assert any(item["file"] == "tests/local_helper.py" and item["problem"] == "Network module: socket"
               for item in audit_tests(tmp_path))
