# Author: <STUDENT_1_NAME> | Student ID: <STUDENT_1_ID>
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/mcp_server.py — Serve role-bound run artifacts over MCP stdio.
"""Run one artifact server for an agent, with its identity fixed at startup."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.fastmcp.exceptions import ToolError
except ModuleNotFoundError as exc:
    if exc.name != "mcp.server.fastmcp":
        raise
    # SDK 2.x renamed FastMCP and requires ToolError to expose expected failures.
    from mcp.server import MCPServer as FastMCP
    from mcp.server.mcpserver.exceptions import ToolError

from .permissions import ROLE_WRITE_ALLOW, can_read, can_write
from .run_store import append_json_line, atomic_write_text, safe_join

MAX_WRITE_BYTES = 1024 * 1024


class ArtifactError(ValueError, ToolError):
    """An expected artifact failure whose message is safe to send over MCP."""


def create_server(run_dir: Path, role: str, agent_name: str) -> FastMCP:
    """Create tools bound to one existing run and coordinator-selected role.

    Args:
        run_dir: Directory containing this run's artifacts.
        role: Orchestrator, coding or testing policy.
        agent_name: Instance identifier recorded in the audit log.

    Returns:
        A configured server ready to start its stdio transport.
    """
    root = run_dir.resolve(strict=True)
    if not root.is_dir() or role not in ROLE_WRITE_ALLOW:
        raise ValueError("An existing run directory and a known role are required")
    mcp = FastMCP("ai-coder-artifacts")

    @contextmanager
    def audit(tool: str, path: str) -> Iterator[dict[str, Any]]:
        """Record one result per call, including failures before any bytes move."""
        record = {"ts": datetime.now(timezone.utc).isoformat(), "agent": agent_name,
                  "role": role, "tool": tool, "path": path, "ok": False,
                  "bytes": 0, "error": None}
        try:
            yield record
            record["ok"] = True
        except (ValueError, OSError) as exc:
            # OS exceptions can include the absolute host path. The client has its run-relative path.
            detail = exc.strerror or type(exc).__name__ if isinstance(exc, OSError) else str(exc)
            record["error"] = detail
            raise ArtifactError(detail) from exc
        finally:
            append_json_line(safe_join(root, "mcp_audit.jsonl"), record)

    @mcp.tool()
    def read_artifact(path: str) -> str:
        """Read a UTF-8 text artifact using its run-relative POSIX path."""
        with audit("read_artifact", path) as record:
            if not can_read(role, path):
                raise ValueError("Read denied for this artifact path")
            target = safe_join(root, path)
            try:
                data = target.read_bytes()
            except FileNotFoundError as exc:
                raise ValueError("NOT_FOUND: artifact does not exist") from exc
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("Artifact must contain UTF-8 text") from exc
            if "\x00" in text:
                raise ValueError("Artifact text contains a NUL byte")
            record["bytes"] = len(data)
            return text

    @mcp.tool()
    def write_artifact(path: str, content: str) -> str:
        """Atomically publish up to 1 MiB of UTF-8 text within this role's write scope."""
        with audit("write_artifact", path) as record:
            if not can_write(role, path):
                raise ValueError("Write denied for this role and artifact path")
            target = safe_join(root, path)
            size = len(content.encode("utf-8"))
            if size > MAX_WRITE_BYTES:
                raise ValueError("Artifact exceeds the 1 MiB UTF-8 write limit")
            if "\x00" in content:
                raise ValueError("Artifact text contains a NUL byte")
            atomic_write_text(target, content)
            record["bytes"] = size
            return json.dumps({"ok": True, "path": path, "bytes": size})

    @mcp.tool()
    def list_artifacts(prefix: str = "") -> str:
        """List readable files as sorted POSIX paths beginning with a literal prefix."""
        with audit("list_artifacts", prefix) as record:
            if prefix:
                candidate = prefix.removesuffix("/")
                if not can_read(role, candidate):
                    raise ValueError("Invalid or denied artifact prefix")
                safe_join(root, candidate)

            def visible(rel: str) -> bool:
                """Prune private paths and filesystem aliases before traversing them."""
                if not can_read(role, rel):
                    return False
                try:
                    safe_join(root, rel)
                except (OSError, ValueError):
                    return False
                return True

            paths: list[str] = []
            for directory, folders, files in os.walk(root, followlinks=False):
                parent = Path(directory).relative_to(root)
                folders[:] = [
                    name for name in folders
                    if name.casefold() not in {"__pycache__", ".pytest_cache"}
                    and (parent / name).as_posix().casefold() != "snapshots"
                    and visible((parent / name).as_posix())
                ]
                for name in files:
                    rel = (parent / name).as_posix()
                    if rel.startswith(prefix) and visible(rel) and (root / rel).is_file():
                        paths.append(rel)
            payload = json.dumps(sorted(paths), ensure_ascii=False)
            record["bytes"] = len(payload.encode("utf-8"))
            return payload

    return mcp


def main() -> None:
    """Parse the coordinator's fixed run and role, reserving stdout for MCP."""
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--role", choices=tuple(ROLE_WRITE_ALLOW), required=True)
    parser.add_argument("--agent-name", required=True)
    args = parser.parse_args()
    if not args.run_dir.is_dir():
        parser.error("--run-dir must be an existing directory")
    create_server(args.run_dir, args.role, args.agent_name).run()


if __name__ == "__main__":
    main()
