# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_mcp.py — Exercise role boundaries and artifact handoffs over real stdio.
"""Offline tests for the bundled role-bound MCP server and client."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from ai_coder.mcp_client import ArtifactClient, HandoffError
from ai_coder.permissions import can_read, can_write, glob_match
from ai_coder.run_store import RunLogger, RunStore, safe_join


def test_policy_and_portable_globs() -> None:
    """Keep path separators, directory depth and role ownership meaningful."""
    assert glob_match("**/test_?.py", "test_a.py")
    assert glob_match("**/test_?.py", "project/tests/test_a.py")
    assert not glob_match("*.py", "nested/code.py")
    assert not glob_match("a?.py", "a/.py")
    assert not glob_match("test.py", "testXpy")
    assert can_write("orchestrator", "build_plan.md")
    assert not can_write("orchestrator", "project/app.py")
    assert can_write("testing", "reports/test_plan_more.json")
    assert can_write("testing", "reports/triage_attempt_1.json")
    assert not can_write("testing", "reports/triage/deeper.json")
    assert not can_write("testing", "reports/test_attempt_1.json")
    assert not can_write("coding", "project/tests")
    assert not can_write("coding", "project/Tests/owned.py")
    assert can_read("testing", "project/config.py")
    assert not can_read("unbound", "brief.md")
    for invalid in ("../x", "x/../brief.md", "/abs", "C:/x", r"project\tests\x", "x\x00y"):
        assert not can_read("coding", invalid)
        assert not can_write("coding", invalid)
    assert not can_read("orchestrator", "project/.env.local")
    assert not can_read("testing", "project/.env-dir/key.txt")


def test_role_handoff_and_audit_over_stdio(tmp_path: Path) -> None:
    """Pass Unicode artifacts across three role-bound servers and audit both outcomes."""
    source = "# café\r\nanswer = 42\r\n"
    logger = RunLogger(tmp_path)

    async def handoff() -> None:
        """Each agent opens and closes its own subprocess in this task."""
        async with ArtifactClient(tmp_path, "orchestrator", "planner", logger) as planner:
            await planner.write("build_plan.json", '{"task":"implement"}')
            await planner.write("build_plan.md", "Implement the application")
            with pytest.raises(HandoffError):
                await planner.write("project/pkg/code.py", "outside planning scope")

        async with ArtifactClient(tmp_path, "coding", "worker", logger) as writer:
            assert await writer.read("build_plan.json") == '{"task":"implement"}'
            await writer.write("project/pkg/code.py", source)
            await writer.write("project/pkg/empty.py", "")
            assert await writer.read("project/pkg/empty.py") == ""
            with pytest.raises(HandoffError) as denied:
                await writer.write("project/tests/x.py", "untouched")
            assert (denied.value.role, denied.value.tool, denied.value.path) == (
                "coding", "write_artifact", "project/tests/x.py"
            )
            with pytest.raises(HandoffError):
                await writer.write("../x", "outside")
            assert await writer.read_optional("missing.md") is None
            with pytest.raises(HandoffError):
                await writer.read_optional("project/.env.local")

        async with ArtifactClient(tmp_path, "testing", "tester", logger) as reader:
            assert await reader.read_many(["project/pkg/code.py", "project/pkg/empty.py"]) == {
                "project/pkg/code.py": source,
                "project/pkg/empty.py": "",
            }
            await reader.write("project/tests/x.py", "assert True")
            await reader.write("reports/test_plan_original.json", "{}")
            await reader.write("reports/triage_1.json", "{}")
            with pytest.raises(HandoffError):
                await reader.write("project/pkg/code.py", "overwrite")

    asyncio.run(handoff())
    assert (tmp_path / "project/pkg/code.py").read_bytes() == source.encode("utf-8")
    audit_text = (tmp_path / "mcp_audit.jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in audit_text.splitlines()]
    assert len(records) == 17
    assert set(records[0]) == {"ts", "agent", "role", "tool", "path", "ok", "bytes", "error"}
    app_write = next(rec for rec in records
                     if rec["path"] == "project/pkg/code.py" and rec["agent"] == "worker")
    assert app_write["bytes"] == len(source.encode("utf-8"))
    assert app_write["ok"] is True
    denied_write = next(rec for rec in records if rec["path"] == "project/tests/x.py")
    assert not denied_write["ok"] and denied_write["error"]
    assert {rec["agent"] for rec in records} == {"planner", "worker", "tester"}
    log_text = (tmp_path / "run_log.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in log_text.splitlines()]
    assert sum(event["event"] == "mcp_call" for event in events) == len(records)


def test_lists_and_payload_boundaries_over_stdio(tmp_path: Path) -> None:
    """Honor literal prefixes, omit private trees, and measure UTF-8 bytes."""
    for rel in ("project/.env.test", "project/nested/__pycache__/mod.pyc",
                "project/.pytest_cache/info", "snapshots/v1/app.py"):
        file = tmp_path / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"hidden")
    (tmp_path / "project/binary.bin").write_bytes(b"\xff")

    async def check_artifacts() -> None:
        """Write and list the same artifacts visible to the subsequent agent."""
        async with ArtifactClient(tmp_path, "coding", "worker") as client:
            await client.write("project/mod_a.py", "a")
            await client.write("project/mod_b.py", "b")
            assert await client.list("project/mod_") == ["project/mod_a.py", "project/mod_b.py"]
            assert await client.list("project/") == ["project/binary.bin", "project/mod_a.py",
                                                     "project/mod_b.py"]
            assert all(not path.startswith("snapshots/") for path in await client.list())
            with pytest.raises(HandoffError):
                await client.list("../")
            with pytest.raises(HandoffError):
                await client.read_optional("project/binary.bin")
            boundary = "é" * 524_288
            await client.write("project/large.txt", boundary)
            with pytest.raises(HandoffError):
                await client.write("project/large.txt", boundary + "x")
            assert (tmp_path / "project/large.txt").read_bytes() == boundary.encode("utf-8")

    asyncio.run(check_artifacts())


def test_run_lifecycle_and_snapshot_restore(tmp_path: Path) -> None:
    """Restore an attempt and verify its source and tests together after reopening the run."""
    manifest = [{"name": "brief.md", "type": "md", "chars": 8, "error": None}]
    store = RunStore.create(tmp_path, "A brief.", manifest)
    assert store.read_text("brief.md") == "A brief."
    assert store.read_json("input_manifest.json") == manifest
    initial = store.read_json("status.json")
    assert (initial["state"], initial["stage"]) == ("running", "created")
    assert json.loads(store.read_text("run_log.jsonl"))["event"] == "run_created"
    store.write_json("build_plan.json", {"project_name": "Example"})
    store.write_text("project/mod.py", "value = 1\n")
    store.write_text("project/tests/test_mod.py", "assert value == 1\n")
    store.write_text("project/__pycache__/mod.pyc", "cache")
    snapshot = store.snapshot_project("attempt_1")
    assert snapshot == store.snapshots_dir / "attempt_1"
    assert not (snapshot / "__pycache__").exists()
    store.write_text("project/mod.py", "value = 2\n")
    store.write_text("project/tests/test_mod.py", "assert value == 2\n")
    store.write_text("project/new.txt", "only in attempt 2")
    reopened = RunStore.open(tmp_path, store.run_id)
    reopened.restore_snapshot("attempt_1")
    assert reopened.list_project_files() == ["mod.py", "tests/test_mod.py"]
    assert reopened.read_text("project/mod.py") == "value = 1\n"
    assert reopened.read_text("project/tests/test_mod.py") == "assert value == 1\n"
    reopened.set_status(state="succeeded", stage="finalize")
    assert reopened.read_json("status.json")["created"] == initial["created"]
    second = RunStore.create(tmp_path, "A brief.", manifest)
    assert second.run_id != store.run_id
    runs = RunStore.list_runs(tmp_path)
    assert [run["run_id"] for run in runs] == [second.run_id, store.run_id]
    assert runs[1]["project_name"] == "Example" and runs[1]["state"] == "succeeded"


def test_snapshot_and_run_names_stay_confined(tmp_path: Path) -> None:
    """Validate snapshot labels and run names as well as paths used for direct writes."""
    store = RunStore.create(tmp_path / "runs", "brief", [])
    with pytest.raises(ValueError):
        store.snapshot_project("../sibling")
    with pytest.raises(ValueError):
        store.restore_snapshot("../sibling")
    with pytest.raises(ValueError):
        RunStore.open(tmp_path / "runs", "../sibling")
    with pytest.raises(FileNotFoundError):
        RunStore.open(tmp_path / "runs", "absent")
    with pytest.raises(ValueError):
        safe_join(store.run_dir, "")
    with pytest.raises(ValueError):
        store.write_text("project/../../sibling.txt", "denied")
    assert not (tmp_path / "runs/sibling.txt").exists()
