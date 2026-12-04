# Author: Nanfang Yang | Student ID: 14544976
"""Extract requirement text and describe the outcome of each upload."""

from __future__ import annotations

import io
from pathlib import Path

from docx import Document
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

UPLOAD_TYPES = ("md", "txt", "pdf", "docx")
MAX_UPLOAD_MB = 10
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024**2
EMPTY_TEXT = "No text could be extracted. The document may be blank or scanned."


def _extract_text(file_type: str, data: bytes) -> str:
    """Decode text or extract document content without creating a temporary file."""
    if file_type in {"md", "txt"}:
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return data.decode("cp1252")
    if file_type == "pdf":
        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)

    document = Document(io.BytesIO(data))
    blocks = []
    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            if item.text.strip():
                blocks.append(item.text)
        else:
            for row in item.rows:
                cells = [cell.text.strip() for cell in row.cells]
                if any(cells):
                    blocks.append(" | ".join(cells))
    return "\n".join(blocks)


def ingest_files(files: list[tuple[str, bytes]]) -> tuple[str, list[dict]]:
    """Combine extracted files in upload order, with one manifest entry per file."""
    sections = []
    manifest = []
    for name, data in files:
        file_type = Path(name).suffix.lower().removeprefix(".")
        entry = {"name": name, "type": file_type, "chars": 0, "error": None}
        manifest.append(entry)
        if file_type not in UPLOAD_TYPES:
            entry["error"] = "Unsupported file type. Upload MD, TXT, PDF, or DOCX."
            continue
        if len(data) > MAX_UPLOAD_BYTES:
            entry["error"] = f"The file exceeds the {MAX_UPLOAD_MB} MB limit."
            continue
        if not data:
            entry["error"] = EMPTY_TEXT
            continue
        try:
            text = _extract_text(file_type, data).strip()
        except UnicodeDecodeError:
            entry["error"] = "This text file could not be decoded as UTF-8 or Windows-1252."
            continue
        except Exception:
            # Parser exceptions vary by file type and version. Keep other uploads usable.
            entry["error"] = f"Could not extract text from this {file_type.upper()} file."
            continue
        if not text:
            entry["error"] = EMPTY_TEXT
            continue
        entry["chars"] = len(text)
        sections.append(f"===== FILE: {name} =====\n{text}\n")
    return "".join(sections), manifest
