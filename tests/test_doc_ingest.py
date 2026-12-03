# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: tests/test_doc_ingest.py — Unit tests for document ingestion and GUI helper utilities.
"""Verify .md/.txt/.pdf/.docx ingestion, encoding fallbacks, size/type limits, and GUI helpers."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import docx
import pypdf

from ai_coder.doc_ingest import MAX_FILE_BYTES, ingest_files
from ai_coder.events import ProgressEvent
from ai_coder.gui_helpers import (
    build_task_breakdown_rows,
    build_test_loop_rows,
    file_language,
    format_command_result,
    load_run_view,
    worker_table,
    zip_project,
)
from ai_coder.run_store import RunStore
from ai_coder.runner import CommandResult


def _build_minimal_pdf(page_texts: list[str]) -> bytes:
    """Construct a valid minimal PDF 1.4 byte stream containing selectable text pages."""
    objects: list[bytes] = []

    # 1: Catalog, 2: Pages placeholder, 3: Helvetica Font
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(b"")  # filled once page object IDs are known
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    kids_refs: list[str] = []
    for text in page_texts:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_body = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
        content_obj_num = len(objects) + 1
        page_obj_num = len(objects) + 2
        objects.append(
            f"<< /Length {len(stream_body)} >>\nstream\n".encode("ascii")
            + stream_body
            + b"\nendstream"
        )
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj_num} 0 R >>".encode("ascii")
        )
        kids_refs.append(f"{page_obj_num} 0 R")

    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids_refs)}] /Count {len(kids_refs)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def _build_blank_pdf() -> bytes:
    """Create a valid 1-page blank PDF (simulating a scanned PDF without OCR text)."""
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_docx_bytes(paragraphs: list[str], rows: list[list[str]]) -> bytes:
    """Create an in-memory .docx document with body paragraphs and a table."""
    document = docx.Document()
    for para in paragraphs:
        document.add_paragraph(para)
    if rows:
        table = document.add_table(rows=len(rows), cols=len(rows[0]))
        for r_idx, row_vals in enumerate(rows):
            for c_idx, cell_val in enumerate(row_vals):
                table.rows[r_idx].cells[c_idx].text = cell_val
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_ingest_md_and_txt_preserves_upload_order_and_separators() -> None:
    """Markdown and plain text files combine in exact upload order with FILE headers."""
    combined, manifest = ingest_files([
        ("overview.md", b"# App Overview\nREQ-01: Must filter items."),
        ("notes.txt", b"REQ-02: Must rank items."),
    ])

    expected = (
        "===== FILE: overview.md =====\n"
        "# App Overview\nREQ-01: Must filter items.\n"
        "===== FILE: notes.txt =====\n"
        "REQ-02: Must rank items.\n"
    )
    assert combined == expected
    assert len(manifest) == 2
    assert manifest[0]["name"] == "overview.md"
    assert manifest[0]["type"] == "md"
    assert manifest[0]["chars"] > 0
    assert manifest[0]["error"] is None
    assert manifest[1]["name"] == "notes.txt"
    assert manifest[1]["type"] == "txt"
    assert manifest[1]["error"] is None


def test_ingest_text_encoding_fallbacks_utf8_sig_and_cp1252() -> None:
    """UTF-8 BOM is stripped cleanly and non-UTF-8 Windows-1252 bytes fall back to cp1252."""
    utf8_bom = "REQ-01: UTF-8 with BOM".encode("utf-8-sig")
    # 0x93 / 0x94 are curly quotes in Windows-1252 and invalid continuation bytes in UTF-8.
    cp1252_bytes = b"REQ-02: \x93Smart quotes\x94 and caf\xe9"

    combined, manifest = ingest_files([
        ("bom.md", utf8_bom),
        ("legacy.txt", cp1252_bytes),
    ])

    assert "\ufeff" not in combined
    assert "REQ-01: UTF-8 with BOM" in combined
    assert "REQ-02: “Smart quotes” and café" in combined
    assert all(m["error"] is None for m in manifest)


def test_ingest_pdf_extracts_all_pages() -> None:
    """Multi-page PDF bytes are extracted via pypdf and concatenated."""
    pdf_bytes = _build_minimal_pdf([
        "REQ-01: Science category feed",
        "REQ-02: Technology category feed",
    ])
    combined, manifest = ingest_files([("spec.pdf", pdf_bytes)])

    assert "===== FILE: spec.pdf =====" in combined
    assert "REQ-01: Science category feed" in combined
    assert "REQ-02: Technology category feed" in combined
    assert manifest[0]["type"] == "pdf"
    assert manifest[0]["error"] is None
    assert manifest[0]["chars"] > 0


def test_ingest_docx_extracts_paragraphs_and_pipe_joined_tables() -> None:
    """Word .docx files extract both body paragraphs and ' | '-joined table cells."""
    docx_bytes = _build_docx_bytes(
        paragraphs=["Daily Digest Functional Specification"],
        rows=[
            ["ID", "Priority", "Description"],
            ["REQ-01", "must", "Support category preferences"],
        ],
    )
    combined, manifest = ingest_files([("requirements.docx", docx_bytes)])

    assert "===== FILE: requirements.docx =====" in combined
    assert "Daily Digest Functional Specification" in combined
    assert "ID | Priority | Description" in combined
    assert "REQ-01 | must | Support category preferences" in combined
    assert manifest[0]["type"] == "docx"
    assert manifest[0]["error"] is None


def test_ingest_rejects_unsupported_types_and_oversized_files_without_crashing() -> None:
    """Unsupported extensions and >10 MB payloads record manifest errors and allow valid peers."""
    oversized = b"A" * (MAX_FILE_BYTES + 1)
    combined, manifest = ingest_files([
        ("diagram.png", b"\x89PNG\r\n\x1a\n"),
        ("huge.txt", oversized),
        ("valid.md", b"REQ-05: Keep working."),
    ])

    assert combined == "===== FILE: valid.md =====\nREQ-05: Keep working.\n"
    assert len(manifest) == 3
    assert manifest[0]["error"] is not None and "Unsupported" in manifest[0]["error"]
    assert manifest[1]["error"] is not None and "10 MB" in manifest[1]["error"]
    assert manifest[2]["error"] is None and manifest[2]["chars"] == len("REQ-05: Keep working.")


def test_ingest_corrupt_pdf_and_empty_scanned_pdf_handling() -> None:
    """Corrupt archives produce manifest error; blank/scanned PDFs produce manifest warning."""
    blank_pdf = _build_blank_pdf()
    combined, manifest = ingest_files([
        ("corrupt.pdf", b"not-a-valid-pdf"),
        ("scanned.pdf", blank_pdf),
    ])

    assert combined == ""
    assert manifest[0]["error"] is not None
    assert manifest[1]["error"] is None
    assert manifest[1]["chars"] == 0
    assert manifest[1]["warning"] is not None and "empty" in manifest[1]["warning"].lower()


def test_zip_project_excludes_caches_and_loads_run_view(tmp_path: Path) -> None:
    """GUI helpers exclude cache directories from project ZIPs and load partial runs safely."""
    runs_dir = tmp_path / "runs"
    store = RunStore.create(runs_dir, "Sample brief", [{"name": "brief.md", "type": "md", "chars": 12, "error": None}])
    store.write_text("project/pkg/__init__.py", "X = 1\n")
    store.write_text("project/tests/test_pkg.py", "def test_x():\n    assert True\n")
    cache_dir = store.project_dir / "__pycache__"
    cache_dir.mkdir(parents=True)
    (cache_dir / "mod.cpython-311.pyc").write_bytes(b"\x00\x01")

    for idx in range(250):
        store.logger.log("step_event", index=idx)

    archive_bytes = zip_project(store.project_dir)
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
        names = sorted(zf.namelist())
    assert names == ["pkg/__init__.py", "tests/test_pkg.py"]

    view = load_run_view(store.run_dir)
    assert view["source_files"] == ["pkg/__init__.py"]
    assert view["test_files"] == ["tests/test_pkg.py"]
    assert len(view["log_lines"]) == 200
    assert file_language("pkg/__init__.py") == "python"
    assert "TIMED OUT" in format_command_result(
        CommandResult(["python", "example.py"], 124, "out", "err", 60.0, True)
    )


def test_worker_and_table_builders() -> None:
    """worker_table shows only instantiated coding workers and reconciles finalize done."""
    events = [
        ProgressEvent("orchestrator", "orchestrator_agent", "done", "Plan ready"),
        ProgressEvent("coding", "coordinator", "started", "2 workers", data={"worker_count": 2}),
        ProgressEvent("coding", "coding_agent_1", "done", "Done T1", data={"task_id": "T1"}),
        ProgressEvent("finalize", "runner", "started", "Verifying"),
        ProgressEvent("finalize", "coordinator", "done", "All checks passed", attempt=1),
    ]
    rows = worker_table(events)
    agents = [r["agent"] for r in rows]
    assert "coding_agent_1" in agents
    assert "coding_agent_2" in agents
    assert "coding_agent_3" not in agents
    runner_row = next(r for r in rows if r["agent"] == "runner")
    assert runner_row["state"] == "done"

    task_rows = build_task_breakdown_rows(
        {"tasks": [{"id": "T1", "title": "Core", "depends_on": [], "files": ["pkg/core.py"]}]},
        {"tasks": {"T1": {"worker": "coding_agent_1", "status": "done"}}},
    )
    assert task_rows[0]["Assigned Worker"] == "coding_agent_1"

    loop_rows = build_test_loop_rows({
        "history": [
            {"attempt": 0, "collected": 12, "passed": 9, "pass_rate": 0.75, "triage_counts": {"APP_BUG": 2, "TEST_BUG": 1}},
        ]
    })
    assert loop_rows[0]["Pass %"] == 75.0
    assert loop_rows[0]["APP_BUG"] == 2


def test_streamlit_app_loads_without_keys_and_views_past_runs(tmp_path: Path, monkeypatch) -> None:
    """app.py loads without API keys, disables Generate, warns user, and replays past runs."""
    from streamlit.testing.v1 import AppTest

    from ai_coder.config import Settings

    repo_root = Path(__file__).resolve().parents[1]
    runs_dir = tmp_path / "runs"
    store = RunStore.create(runs_dir, "Saved brief", [{"name": "brief.md", "type": "md", "chars": 11, "error": None}])
    store.write_json(
        "build_plan.json",
        {
            "project_name": "Saved Demo",
            "package": "saved_demo",
            "summary": "Offline saved project.",
            "requirements": [{"id": "REQ-01", "text": "Do X", "source_quote": "Do X", "priority": "must"}],
            "tasks": [{"id": "T1", "title": "Core", "depends_on": [], "files": ["saved_demo/__init__.py"]}],
        },
    )
    store.write_text("project/saved_demo/__init__.py", "VALUE = 42\n")
    store.write_text("project/README.md", "# Saved Demo\nRun `python example.py`.\n")
    store.write_json("usage.json", {"fake-model": {"numApiCalls": 3, "totalTokens": 150}})
    store.set_status(state="succeeded", stage="finalize", message="All checks passed.")

    no_key_settings = Settings(
        model_id="gemini-4-hydrogen",
        api_keys=(),
        repo_root=repo_root,
        runs_dir=runs_dir,
    )
    monkeypatch.setattr("ai_coder.config.load_settings", lambda require_keys=False: no_key_settings)

    at = AppTest.from_file(str(repo_root / "app.py"), default_timeout=20)
    at.run()
    assert not at.exception
    all_warnings = [*at.warning, *at.sidebar.warning]
    assert any("No Gemini API keys" in w.value for w in all_warnings)

    gen_btn = next(b for b in at.button if "Generate" in b.label)
    assert gen_btn.disabled is True

    # Select the saved run in the sidebar Past runs selectbox and verify Results render cleanly.
    at.sidebar.selectbox[0].select(store.run_id).run()
    assert not at.exception
    assert any("Saved Demo" in h.value for h in at.header)


def test_streamlit_app_with_keys_flags_empty_input_and_loads_sample(tmp_path: Path, monkeypatch) -> None:
    """With keys configured, Generate flags empty input and Load Daily Digest sample populates brief."""
    from streamlit.testing.v1 import AppTest

    from ai_coder.config import Settings

    repo_root = Path(__file__).resolve().parents[1]
    with_key_settings = Settings(
        model_id="gemini-4-hydrogen",
        api_keys=(("student_1", "super-secret-key-never-shown"),),
        repo_root=repo_root,
        runs_dir=tmp_path / "runs",
    )
    monkeypatch.setattr("ai_coder.config.load_settings", lambda require_keys=False: with_key_settings)

    at = AppTest.from_file(str(repo_root / "app.py"), default_timeout=20)
    at.run()
    assert not at.exception

    # Ensure raw API key value never appears anywhere in rendered markdown (main or sidebar).
    for md in [*at.markdown, *at.sidebar.markdown]:
        assert "super-secret-key-never-shown" not in md.value

    gen_btn = next(b for b in at.button if "Generate" in b.label)
    assert gen_btn.disabled is False
    gen_btn.click().run()
    assert any("Please describe the application or upload requirement documents" in e.value for e in at.error)

    sample_btn = next(b for b in at.button if "Daily Digest sample" in b.label)
    sample_btn.click().run()
    assert not at.exception
    assert "REQ-01" in at.text_area[0].value


def test_streamlit_app_end_to_end_generate_and_replay(tmp_path: Path, monkeypatch) -> None:
    """app.py runs full Coordinator generation via Generate button and executes Run example and tests."""
    from streamlit.testing.v1 import AppTest

    from ai_coder.config import Settings
    from ai_coder.coordinator import Coordinator as RealCoordinator
    from scripts.smoke_e2e import _make_smoke_router

    repo_root = Path(__file__).resolve().parents[1]
    e2e_settings = Settings(
        model_id="fake-model",
        api_keys=(
            ("student_1", "fake-1"),
            ("student_2", "fake-2"),
            ("student_3", "fake-3"),
            ("student_4", "fake-4"),
        ),
        repo_root=repo_root,
        runs_dir=tmp_path / "runs",
        min_tests=10,
        target_tests=12,
        pass_threshold=0.80,
        max_test_retries=3,
        example_timeout_s=30,
        pytest_timeout_s=60,
    )
    transport, _ = _make_smoke_router()

    class _PatchedCoordinator(RealCoordinator):
        def __init__(self, settings: Settings, progress=None, transport_override=None) -> None:
            super().__init__(settings, progress=progress, transport=transport)

    monkeypatch.setattr("ai_coder.config.load_settings", lambda require_keys=False: e2e_settings)
    monkeypatch.setattr("ai_coder.coordinator.Coordinator", _PatchedCoordinator)

    at = AppTest.from_file(str(repo_root / "app.py"), default_timeout=60)
    at.run()
    assert not at.exception

    sample_btn = next(b for b in at.button if "Daily Digest sample" in b.label)
    sample_btn.click().run()
    assert not at.exception

    gen_btn = next(b for b in at.button if "Generate" in b.label)
    gen_btn.click().run()
    assert not at.exception
    assert any("Run succeeded" in s.value for s in at.success)

    exec_btn = next(b for b in at.button if "Run example and tests" in b.label)
    exec_btn.click().run()
    assert not at.exception


