# Author: Minh Tan Do | Student ID: 13874884
# Project: SWE 119 AI Coder (swe119-ai-coder)
# File: ai_coder/doc_ingest.py — Multi-format requirement document ingestion (.md, .txt, .pdf, .docx).
"""Parse uploaded requirement files into a unified text brief and structured manifest."""

from __future__ import annotations

import io
import logging
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB per uploaded file
SUPPORTED_EXTENSIONS = frozenset({".md", ".txt", ".pdf", ".docx"})


def _clean_filename(raw_name: str) -> str:
    """Return a display-safe basename without directory traversal components."""
    cleaned = raw_name.replace("\\", "/").strip()
    base = Path(cleaned).name if cleaned else ""
    return base or "unnamed"


def _normalize_newlines(text: str) -> str:
    """Normalize CRLF and CR line endings to LF and strip NUL bytes."""
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")


def _decode_text_bytes(data: bytes) -> str:
    """Decode Markdown or plain-text bytes trying UTF-8, UTF-8-sig, then cp1252.

    Tries strict UTF-8 first (stripping a leading UTF-8 BOM if present so file
    headers stay clean), falls back to UTF-8-sig, and finally Windows-1252 so
    exported requirement notes with curly quotes or accented characters succeed.

    Args:
        data: Raw file bytes for a .md or .txt document.

    Returns:
        Decoded Unicode string with normalized LF line endings.

    Raises:
        UnicodeDecodeError: If all three encodings fail to decode the byte stream.
    """
    last_exc: UnicodeDecodeError | None = None
    for encoding in ("utf-8", "utf-8-sig", "cp1252"):
        try:
            decoded = data.decode(encoding)
            if encoding in {"utf-8", "utf-8-sig"}:
                decoded = decoded.lstrip("\ufeff")
            return _normalize_newlines(decoded)
        except UnicodeDecodeError as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def _extract_pdf_text(data: bytes) -> str:
    """Extract text across all pages of a PDF byte buffer via pypdf.

    Args:
        data: Raw bytes of a .pdf document.

    Returns:
        Concatenated page texts separated by newlines.
    """
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    pages: list[str] = []
    for page in reader.pages:
        page_text = page.extract_text() or ""
        cleaned = _normalize_newlines(page_text).strip()
        if cleaned:
            pages.append(cleaned)
    return "\n\n".join(pages)


def _extract_docx_text(data: bytes) -> str:
    """Extract paragraph text and pipe-joined table rows from a .docx byte buffer.

    Both body paragraphs and tables are collected because functional requirement
    documents commonly place requirement IDs and acceptance criteria inside tables.

    Args:
        data: Raw bytes of a .docx document.

    Returns:
        Combined text of paragraphs and ``" | "``-joined table rows.
    """
    import docx

    document = docx.Document(io.BytesIO(data))
    blocks: list[str] = []

    for para in document.paragraphs:
        text = _normalize_newlines(para.text).strip()
        if text:
            blocks.append(text)

    for table in document.tables:
        for row in table.rows:
            cells = [_normalize_newlines(cell.text).strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                blocks.append(" | ".join(cells))

    return "\n".join(blocks)


def ingest_files(files: list[tuple[str, bytes]]) -> tuple[str, list[dict]]:
    """Convert uploaded ``(name, bytes)`` pairs into a combined brief and manifest.

    Files are processed in upload order. Unsupported extensions, files exceeding
    10 MB, and corrupt archives/PDFs are recorded with a manifest ``error`` rather
    than raising exceptions so one bad attachment never crashes the GUI. Valid
    files whose extracted text is empty (such as a blank file or scanned PDF
    without OCR) record a manifest ``warning``.

    Args:
        files: Ordered sequence of ``(filename, raw_bytes)`` tuples from the uploader.

    Returns:
        Tuple ``(combined_text, manifest)`` where ``combined_text`` concatenates
        each non-empty valid file as ``===== FILE: <name> =====\\n<text>\\n`` and
        ``manifest`` lists ``{"name", "type", "chars", "error", "warning"}`` dicts.
    """
    sections: list[str] = []
    manifest: list[dict] = []

    for raw_name, data in files:
        name = _clean_filename(raw_name)
        ext = Path(name).suffix.lower()
        file_type = ext.lstrip(".") if ext else "unknown"

        if not isinstance(data, (bytes, bytearray, memoryview)):
            manifest.append({
                "name": name,
                "type": file_type,
                "chars": 0,
                "error": f"Invalid byte payload for '{name}'.",
                "warning": None,
            })
            continue

        raw_bytes = bytes(data)

        if ext not in SUPPORTED_EXTENSIONS:
            supported_list = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            msg = f"Unsupported file type '{ext or 'none'}' for '{name}'. Supported: {supported_list}."
            _LOGGER.warning("Rejected unsupported upload %s (%s)", name, ext)
            manifest.append({
                "name": name,
                "type": file_type,
                "chars": 0,
                "error": msg,
                "warning": None,
            })
            continue

        if len(raw_bytes) > MAX_FILE_BYTES:
            size_mb = len(raw_bytes) / (1024 * 1024)
            msg = f"File '{name}' is {size_mb:.1f} MB, exceeding the 10 MB limit."
            _LOGGER.warning("Rejected oversized upload %s (%d bytes)", name, len(raw_bytes))
            manifest.append({
                "name": name,
                "type": file_type,
                "chars": 0,
                "error": msg,
                "warning": None,
            })
            continue

        try:
            if ext in {".md", ".txt"}:
                extracted = _decode_text_bytes(raw_bytes)
            elif ext == ".pdf":
                extracted = _extract_pdf_text(raw_bytes)
            else:
                extracted = _extract_docx_text(raw_bytes)
        except Exception as exc:
            msg = f"Failed to parse '{name}': {type(exc).__name__}: {exc}"
            _LOGGER.warning("Failed to ingest %s: %s", name, exc)
            manifest.append({
                "name": name,
                "type": file_type,
                "chars": 0,
                "error": msg,
                "warning": None,
            })
            continue

        trimmed = extracted.strip()
        if not trimmed:
            warn_msg = (
                f"Extracted text from '{name}' is empty "
                "(the file may be blank or an image-only/scanned PDF without selectable text)."
            )
            _LOGGER.warning("Empty text extracted from %s", name)
            manifest.append({
                "name": name,
                "type": file_type,
                "chars": 0,
                "error": None,
                "warning": warn_msg,
            })
            continue

        clean_body = extracted.rstrip("\n")
        sections.append(f"===== FILE: {name} =====\n{clean_body}\n")
        manifest.append({
            "name": name,
            "type": file_type,
            "chars": len(clean_body),
            "error": None,
            "warning": None,
        })

    return "".join(sections), manifest
