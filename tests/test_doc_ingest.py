# Author: Nanfang Yang | Student ID: 14544976
"""Verify requirement uploads with self-contained, offline document fixtures."""

from io import BytesIO

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from ai_coder.doc_ingest import EMPTY_TEXT, MAX_UPLOAD_BYTES, ingest_files


def _pdf_bytes(*pages: bytes) -> bytes:
    """Build an in-memory PDF using uncompressed page text and a built-in font."""
    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=200)
        if text:
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
            })
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 12 Tf 20 100 Td (" + text + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_markdown_utf8():
    """Preserve Markdown syntax and UTF-8 text in the merged brief."""
    source = "# Café requirements"
    text, manifest = ingest_files([("brief.MD", source.encode())])
    assert text == f"===== FILE: brief.MD =====\n{source}\n"
    assert manifest == [{"name": "brief.MD", "type": "md", "chars": len(source), "error": None}]


@pytest.mark.parametrize("data, expected", [
    (b"plain text", "plain text"),
    ("with BOM".encode("utf-8-sig"), "with BOM"),
    (b"Reader\x92s digest", "Reader’s digest"),
])
def test_text_encodings(data, expected):
    """Read plain UTF-8, strip a UTF-8 BOM, and fall back to Windows-1252."""
    text, manifest = ingest_files([("brief.txt", data)])
    assert text == f"===== FILE: brief.txt =====\n{expected}\n"
    assert manifest[0]["error"] is None
    assert manifest[0]["chars"] == len(expected)


def test_pdf_multiple_pages():
    """Extract real PDF text from each page in order."""
    text, manifest = ingest_files([("brief.pdf", _pdf_bytes(b"First page", b"Second page"))])
    assert text == "===== FILE: brief.pdf =====\nFirst page\nSecond page\n"
    assert manifest[0]["error"] is None


def test_docx_paragraph_and_table():
    """Read DOCX paragraphs and join table cells with the expected delimiter."""
    document = Document()
    document.add_paragraph("Document requirement")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Category"
    table.cell(0, 1).text = "Science"
    document.add_paragraph("Then rank the results.")
    buffer = BytesIO()
    document.save(buffer)

    text, manifest = ingest_files([("brief.docx", buffer.getvalue())])
    assert text == "===== FILE: brief.docx =====\nDocument requirement\nCategory | Science\nThen rank the results.\n"
    assert manifest[0]["chars"] == len("Document requirement\nCategory | Science\nThen rank the results.")
    assert manifest[0]["error"] is None


def test_multiple_files_preserve_upload_order():
    """Keep file order and retain an invalid upload in the manifest only."""
    text, manifest = ingest_files([
        ("second.txt", b"Two"), ("ignored.csv", b"invalid"), ("first.md", b"One"),
    ])
    assert text == "===== FILE: second.txt =====\nTwo\n===== FILE: first.md =====\nOne\n"
    assert [entry["name"] for entry in manifest] == ["second.txt", "ignored.csv", "first.md"]
    assert "Unsupported" in manifest[1]["error"]
    assert ingest_files([]) == ("", [])


@pytest.mark.parametrize("name, data", [
    ("empty.txt", b""),
    ("blank.md", b" \n \t "),
    ("unsearchable.pdf", _pdf_bytes(b"")),
])
def test_empty_file_or_extraction(name, data):
    """Flag blank text and image-only-style PDFs without adding a heading to the brief."""
    text, manifest = ingest_files([(name, data)])
    assert text == ""
    assert manifest[0]["chars"] == 0
    assert manifest[0]["error"] == EMPTY_TEXT


def test_unsupported_type():
    """Reject files outside the accepted extension list."""
    text, manifest = ingest_files([("brief.png", b"some image bytes")])
    assert not text
    assert "Unsupported" in manifest[0]["error"]


def test_file_size_limit():
    """Accept exactly 10 MB and reject anything larger before parsing."""
    text, manifest = ingest_files([
        ("max.txt", b"x" + b" " * (MAX_UPLOAD_BYTES - 1)),
        ("too-large.txt", b"x" * (MAX_UPLOAD_BYTES + 1)),
    ])
    assert text == "===== FILE: max.txt =====\nx\n"
    assert manifest[0]["error"] is None
    assert "10 MB" in manifest[1]["error"]


@pytest.mark.parametrize("name, data", [
    ("broken.pdf", b"not a PDF"),
    ("broken.docx", b"not a DOCX"),
    ("broken.txt", b"\x81\x8d"),
])
def test_extraction_failure_does_not_stop_other_files(name, data):
    """Record parse and decoding failures while importing a neighboring valid file."""
    text, manifest = ingest_files([(name, data), ("good.md", b"valid")])
    assert text == "===== FILE: good.md =====\nvalid\n"
    assert manifest[0]["chars"] == 0
    assert manifest[0]["error"]
    assert manifest[1]["error"] is None
