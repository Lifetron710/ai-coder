# Author: Nanfang Yang | Student ID: 14544976
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_coordinator.py — Exercise the complete generation and repair pipeline.
"""Coordinator integration tests use real MCP, local subprocesses and scripted replies."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_coder.coordinator import Coordinator, _integration_fixes
from ai_coder.llm_client import TransportError
from ai_coder.run_store import RunStore
from tests.fakes import FakeTransport
from tests.test_plan_schema import make_valid_plan
from tests.test_worker_pool import _make_settings, _task_id_from_prompt, _valid_files_for_task


@pytest.mark.parametrize("release_script", [False, True])
def test_coordinator_generates_and_repairs_example(tmp_path: Path, release_script: bool) -> None:
    """Drive all agents, including one integration repair, with no provider connection."""
    settings = _make_settings(tmp_path)
    plan = make_valid_plan()
    release_path = "scripts/run_all_tests.py"
    if release_script:
        plan["tasks"][-1]["files"].append(release_path)
    source = (
        "import pytest\nfrom daily_digest.core import build_digest\n\n"
        "@pytest.mark.parametrize('limit', range(1, 13))\n"
        "def test_limit(limit):\n"
        "    '''REQ-02: limit bounds the number of articles.'''\n"
        "    stories = [{'title': str(i)} for i in range(20)]\n"
        "    assert build_digest(stories, {}, limit)['items'] == stories[:limit]\n"
    )

    def reply(system: str, prompt: str) -> str:
        """Return the artifact for each real role and inject a broken example once."""
        if "TASK_ID:" in prompt:
            tid = _task_id_from_prompt(prompt)
            files = json.loads(_valid_files_for_task(tid))
            for item in files["files"]:
                if item["path"] == "example.py":
                    item["content"] = "raise ValueError('broken example')"
            if release_script and tid == plan["tasks"][-1]["id"]:
                files["files"].append({"path": release_path, "content": "raise ValueError('broken release')"})
            return json.dumps(files)
        if "WORK_ITEM_ID:" in prompt:
            if "release failed:" in prompt:
                path, content = release_path, "print('Release OK')"
            else:
                assert "broken example" in prompt
                path, content = "example.py", "print('Example OK')"
            return json.dumps({"files": [{"path": path, "content": content}],
                               "disputes": [], "notes": "Fixed the example."})
        if "orchestrator_agent" in system and "Lead Software Engineer" in system:
            return json.dumps(plan)
        return json.dumps({"files": [{"path": "tests/test_limits.py", "content": source}],
                           "test_plan": [{"test_id": "tests/test_limits.py::test_limit",
                                          "req_ids": ["REQ-02"], "derivation": "first limit articles"}]})

    events = []
    brief = "\n".join(req["source_quote"] for req in plan["requirements"])
    if release_script:
        brief += f"\nRun python {release_path}."
    result = Coordinator(settings, progress=events.append, transport=FakeTransport(reply)).generate_sync(brief, [])
    assert result.state == "succeeded", result.message
    store = RunStore.open(settings.runs_dir, result.run_id)
    if release_script:
        report = store.read_json("execution_output.json")
        assert report["release_check"]["stdout"].strip() == "Release OK"
    assert store.read_json("reports/integration_check.json")["ok"]
    assert result.best_attempt == 0 and result.pass_rate == 1.0
    assert result.usage["offline"]["numApiCalls"] == 7 + int(release_script)
    assert store.read_json("execution_output.json")["exit_code"] == 0
    assert store.read_json("status.json")["state"] == "succeeded"
    assert {event.stage for event in events} >= {"orchestrator", "coding", "integration", "test_loop", "finalize"}


def test_stage_failure_preserves_usage(tmp_path: Path) -> None:
    """An empty brief is recorded as a planning failure before a provider call."""
    settings = _make_settings(tmp_path)
    result = Coordinator(settings, transport=FakeTransport([])).generate_sync(" ", [])
    store = RunStore.open(settings.runs_dir, result.run_id)
    assert (result.state, result.failed_stage) == ("failed", "orchestrator")
    assert store.read_json("status.json")["failed_stage"] == "orchestrator"
    assert store.read_json("usage.json") == {}


def test_integration_repair_uses_innermost_owned_file(tmp_path: Path) -> None:
    """A failing imported function is repaired by its owner, not the example author."""
    plan = make_valid_plan()
    project = tmp_path / "project"
    ok = {"exit_code": 0}
    traceback = f'File "{project / "example.py"}", line 1\nFile "{project / "daily_digest/core.py"}", line 2'
    report = {"compile": ok, "import": ok, "example": {"exit_code": 1, "stdout": "", "stderr": traceback},
              "missing_files": ["daily_digest/formatter.py"]}
    items = _integration_fixes(plan, report, project)
    assert {tuple(item["files"]) for item in items} == {("daily_digest/core.py",), ("daily_digest/formatter.py",)}


def test_news_server_startup_repair_targets_the_client_launcher(tmp_path: Path) -> None:
    """Repair a package launch failure even when the example only prints its error."""
    plan = make_valid_plan()
    client = "daily_digest/mcp_client.py"
    plan["tasks"][1]["files"].append(client)
    (tmp_path / "daily_digest").mkdir()
    (tmp_path / client).write_text(
        'params = StdioServerParameters(args=["-m", "daily_digest.news_server"])\n',
        encoding="utf-8",
    )
    report = {
        "missing_files": [], "compile": {"exit_code": 0}, "import": {"exit_code": 0},
        "example": {
            "exit_code": 1,
            "stdout": "No module named daily_digest.news_server.__main__; "
                      "'daily_digest.news_server' is a package and cannot be directly executed",
            "stderr": "",
        },
    }
    item, = _integration_fixes(plan, report, tmp_path)
    assert client in item["files"]
    assert "example.py" not in item["files"]


def test_sdk_startup_repair_targets_the_failing_server_import(tmp_path: Path) -> None:
    """Give the server worker the SDK import error before the client's wrapper traceback."""
    plan = make_valid_plan()
    server = "daily_digest/news_server.py"
    plan["tasks"][1]["files"].append(server)
    plan["tasks"][2]["files"].append("daily_digest/mcp_client.py")
    report = {
        "missing_files": [], "compile": {"exit_code": 0}, "import": {"exit_code": 0},
        "example": {
            "exit_code": 1, "stdout": "",
            "stderr": (
                f'Traceback (most recent call last):\n  File "{tmp_path / server}", line 1\n'
                "ModuleNotFoundError: No module named 'mcp.server.fastmcp'\n"
                f'Traceback (most recent call last):\n  File "{tmp_path / "daily_digest/mcp_client.py"}", line 1\n'
                "Exception: could not start the MCP server"
            ),
        },
    }
    item, = _integration_fixes(plan, report, tmp_path)
    assert server in item["files"]
    assert "daily_digest/mcp_client.py" not in item["files"]


def test_integration_repair_uses_event_loop_error_before_cleanup(tmp_path: Path) -> None:
    plan = make_valid_plan()
    original = tmp_path / "daily_digest/core.py"
    cleanup = tmp_path / "example.py"
    ok = {"exit_code": 0}
    report = {
        "missing_files": [],
        "compile": ok,
        "import": ok,
        "example": {
            "exit_code": 1,
            "stdout": "",
            "stderr": (
                f'Traceback (most recent call last):\n  File "{original}", line 1\n'
                "RuntimeError: Cannot run the event loop while another loop is running\n\n"
                "During handling of the above exception, another exception occurred:\n\n"
                f'Traceback (most recent call last):\n  File "{cleanup}", line 1\n'
                "asyncio.exceptions.CancelledError\n"
            ),
        },
    }

    items = _integration_fixes(plan, report, tmp_path)

    assert len(items) == 2
    assert any("daily_digest/core.py" in item["files"] for item in items)
    example = next(item for item in items if "example.py" in item["files"])
    assert "await asyncio.to_thread" in example["error_output"]


def test_planner_rejects_omitting_the_requested_project_test_script(tmp_path: Path) -> None:
    """A spec-required project release check must have an owner in the plan."""
    plan = make_valid_plan()

    def reply(_system: str, prompt: str) -> str:
        """Always omit the requested release test script, simulating failed planning repair."""
        return json.dumps(plan)

    result = Coordinator(_make_settings(tmp_path), transport=FakeTransport(reply)).generate_sync(
        "Build Daily Digest. Run all tests with `python scripts/run_all_tests.py`.\n" + "\n".join(req["source_quote"] for req in plan["requirements"]), [],
    )
    assert (result.state, result.failed_stage) == ("failed", "orchestrator")
    assert "scripts/run_all_tests.py" in result.message


def test_planning_rejection_stops_without_repair(tmp_path: Path) -> None:
    """A rejected request has no model output for the planner to repair."""
    settings = _make_settings(tmp_path)
    rejection = TransportError("Insufficient balance.", 402, False, False, False, False)
    result = Coordinator(settings, transport=FakeTransport([rejection])).generate_sync("Build a counter.", [])
    assert result.failed_stage == "orchestrator"
    assert "Insufficient balance" in result.message
    assert result.usage["offline"]["numApiCalls"] == 1


def test_generated_project_runs_with_declared_sdks(tmp_path: Path) -> None:
    """Run a generated Streamlit preview with MCP content and replay its audited tests."""
    settings = _make_settings(tmp_path)
    plan = make_valid_plan()
    plan["dependencies"] = ["mcp", "streamlit"]
    preview_path = "daily_digest/preview.py"
    plan["tasks"][-1]["files"].append(preview_path)
    preview = (
        "from mcp.types import TextContent\nimport streamlit as st\n\n"
        "def show_story(title):\n"
        "    article = TextContent(type='text', text=title)\n"
        "    st.title(article.text)\n"
    )
    tests = (
        "import pytest\nfrom streamlit.testing.v1 import AppTest\n"
        "from pathlib import Path\nfrom mcp.types import TextContent\n\n"
        "@pytest.mark.parametrize('title', ['Headline ' + str(i) for i in range(12)])\n"
        "def test_story_preview(title):\n"
        "    article = TextContent(type='text', text=title)\n"
        "    app = AppTest.from_file(str(Path('daily_digest/preview.py').resolve()))\n"
        "    app.session_state['title'] = article.text\n"
        "    assert app.run().title[0].value == title\n"
    )

    def reply(system: str, prompt: str) -> str:
        """Supply generated files without relying on the model to copy requirements."""
        if "Lead Software Engineer" in system:
            return json.dumps(plan)
        if "TASK_ID:" in prompt:
            tid = _task_id_from_prompt(prompt)
            payload = json.loads(_valid_files_for_task(tid))
            if tid == "T4":
                payload["files"] = [entry for entry in payload["files"] if entry["path"] != "requirements.txt"]
                for entry in payload["files"]:
                    if entry["path"] == "example.py":
                        entry["content"] = (
                            "from streamlit.testing.v1 import AppTest\n"
                            "app = AppTest.from_file('daily_digest/preview.py').run()\n"
                            "print(app.title[0].value)\n"
                        )
                payload["files"].append({"path": preview_path, "content": preview +
                                         "\nshow_story(st.session_state.get('title', 'Example story'))\n"})
            return json.dumps(payload)
        return json.dumps({"files": [{"path": "tests/test_preview.py", "content": tests}],
                           "test_plan": [{"test_id": "tests/test_preview.py::test_story_preview",
                                          "req_ids": ["REQ-03"], "derivation": "render the supplied headline"}]})

    result = Coordinator(settings, transport=FakeTransport(reply)).generate_sync(
        "Build a fixture-backed Daily Digest preview using Streamlit and MCP.\n" + "\n".join(req["source_quote"] for req in plan["requirements"]), [])
    assert result.state == "succeeded", result.message
    store = RunStore.open(settings.runs_dir, result.run_id)
    assert set(store.read_text("project/requirements.txt").splitlines()) == {"mcp", "streamlit", "pytest"}
    report = store.read_json("execution_output.json")
    assert report["example"]["stdout"].strip() == "Example story"
    assert report["summary"]["passed"] == 12


def test_integration_repair_routes_independent_process_errors(tmp_path: Path) -> None:
    plan = make_valid_plan()
    ok = {"exit_code": 0}
    report = {
        "missing_files": [], "compile": ok, "import": ok,
        "example": {
            "exit_code": 1, "stdout": "",
            "stderr": (
                f'Traceback (most recent call last):\n  File "{tmp_path / "daily_digest/core.py"}", line 1\n'
                "ValueError: missing article\n"
                f'Traceback (most recent call last):\n  File "{tmp_path / "example.py"}", line 1\n'
                "TypeError: wrong value type\n"
            ),
        },
    }
    items = _integration_fixes(plan, report, tmp_path)
    assert {item["id"] for item in items} == {"integration-T2", "integration-T4"}


def test_planner_rejects_invented_requirement_quotes(tmp_path: Path) -> None:
    plan = make_valid_plan()
    brief = "\n".join(req["source_quote"] for req in plan["requirements"])
    plan["requirements"][0]["source_quote"] = "A sentence absent from the brief."
    result = Coordinator(
        _make_settings(tmp_path), transport=FakeTransport(lambda *_: json.dumps(plan)),
    ).generate_sync(brief, [])
    assert result.failed_stage == "orchestrator"
    assert "REQ-01 source_quote must be copied from the brief" in result.message


def test_release_failure_targets_generated_test_template(tmp_path: Path) -> None:
    plan = make_valid_plan()
    template = "daily_digest/core.py"
    (tmp_path / template).parent.mkdir()
    (tmp_path / template).write_text(
        'TEST_TEMPLATE = """\ndef test_fixture_pipeline():\n    assert pipeline()\n"""\n',
        encoding="utf-8",
    )
    report = {
        "missing_files": [],
        "release": {
            "exit_code": 1, "stderr": "",
            "stdout": "FAILED test_digest.py::test_fixture_pipeline - RuntimeError: nested event loop",
        },
    }

    item, = _integration_fixes(plan, report, tmp_path)
    assert template in item["files"]


def test_final_release_repair_restores_working_example(tmp_path: Path) -> None:
    import asyncio

    from ai_coder.coordinator import _final_execution

    settings = _make_settings(tmp_path)
    store = RunStore.create(settings.runs_dir, "Release check", [])
    release_path = "scripts/run_all_tests.py"
    plan = make_valid_plan()
    plan["tasks"][-1]["files"].append(release_path)
    store.write_json("build_plan.json", plan)
    store.write_text("project/example.py", "print('ready')\n")
    store.write_text("project/" + release_path, "raise SystemExit(3)\n")
    store.write_text(
        "project/tests/test_release.py",
        "import pytest\n@pytest.mark.parametrize('i', range(10))\n"
        "def test_case(i):\n    assert i < 10\n",
    )

    class Pool:
        async def run_fixes(self, plan, items, stage):
            store.write_text("project/example.py", "raise SystemExit(7)\n")
            store.write_text("project/" + release_path, "print('release ready')\n")
            return [{"changed_files": ["example.py", release_path]}]

    result = asyncio.run(_final_execution(plan, store, Pool(), settings))
    assert result.example.exit_code == 0
    assert result.release_check.exit_code == 3
    assert store.read_text("project/example.py") == "print('ready')\n"
    assert store.read_json("reports/rejected_release_fix_1.json")["example"]["exit_code"] == 7


def test_release_routes_template_and_application_trace(tmp_path: Path) -> None:
    plan = make_valid_plan()
    template = "daily_digest/formatter.py"
    (tmp_path / template).parent.mkdir()
    (tmp_path / template).write_text(
        'TEMPLATE = """\ndef test_digest():\n    pass\n"""\n', encoding="utf-8",
    )
    report = {"missing_files": [], "release": {"exit_code": 1, "stderr": "", "stdout": (
        "daily_digest/core.py:12: in summarize\n"
        "FAILED test_digest.py::test_digest - RuntimeError: missing data\n"
    )}}
    items = _integration_fixes(plan, report, tmp_path)
    assert {"daily_digest/core.py", template} <= {path for item in items for path in item["files"]}


def test_planner_reports_quote_and_ownership_errors_together(tmp_path: Path) -> None:
    plan = make_valid_plan()
    brief = "\n".join(req["source_quote"] for req in plan["requirements"])
    plan["requirements"][0]["source_quote"] = "Invented excerpt"
    plan["tasks"][0]["files"].append("tests/test_misplaced.py")
    prompts = []

    def reply(_, prompt):
        prompts.append(prompt)
        return json.dumps(plan)

    result = Coordinator(
        _make_settings(tmp_path), transport=FakeTransport(reply),
    ).generate_sync(brief + "\nRun python scripts/run_all_tests.py.", [])
    assert result.failed_stage == "orchestrator"
    assert len(prompts) == 3
    errors = prompts[1].split("Errors:", 1)[-1]
    assert "cannot own test file" in errors
    assert "REQ-01 source_quote must be copied" in errors
    assert "Assign scripts/run_all_tests.py" in errors
