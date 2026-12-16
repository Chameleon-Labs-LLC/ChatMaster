"""ChatMaster-ops issue 136: the preview of an ODT/DOCX that cannot be read
must not point at a full-file read that fails the same way."""
from __future__ import annotations

import io
import zipfile

import pytest

from app.image_utils import (
    DocumentRefusedError, create_document_content, extract_docx_text, extract_odt_text,
)

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ODT = "application/vnd.oasis.opendocument.text"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
T = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"


def _zip(name: str, xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, xml)
    return buf.getvalue()


def _docx(body: str, prolog: str = "") -> bytes:
    return _zip("word/document.xml",
                f'<?xml version="1.0"?>{prolog}<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')


def _preview(data: bytes, mime: str, name: str) -> str:
    return create_document_content(data, mime, name, metadata_only=True)["text"]


def test_readable_document_still_offers_the_full_file():
    text = _preview(_docx("<w:p><w:r><w:t>Hello world</w:t></w:r></w:p>"), DOCX, "ok.docx")
    assert "Hello world" in text
    assert "read full file" in text
    assert "cannot be read" not in text


def test_refused_document_names_the_reason_and_asks_for_another_copy():
    data = _docx("<w:p><w:r><w:t>x</w:t></w:r></w:p>", prolog='<!DOCTYPE d [<!ENTITY a "b">]>')
    text = _preview(data, DOCX, "dtd.docx")
    assert "cannot be read" in text and "declares a DTD" in text
    assert "different copy" in text and "PDF or plain text" in text
    assert "read full file" not in text
    assert "Could not generate preview" not in text


@pytest.mark.parametrize("mime,name", [(DOCX, "broken.docx"), (ODT, "broken.odt")])
def test_broken_zip_gives_no_raw_error_and_no_full_read_hint(mime, name):
    text = _preview(b"this is not a zip archive", mime, name)
    assert "it could not be read as a document" in text
    assert "read full file" not in text
    assert "zip" not in text.lower()  # the raw error text is not shown


def test_missing_part_counts_as_unreadable():
    text = _preview(_zip("other.xml", "<a/>"), ODT, "empty.odt")
    assert "it could not be read as a document" in text and "read full file" not in text


def test_policy_refusals_have_their_own_type(monkeypatch):
    with pytest.raises(DocumentRefusedError, match="DTD"):
        extract_docx_text(_docx("", prolog="<!DOCTYPE d>"))
    monkeypatch.setattr("app.image_utils._MAX_XML_PART_BYTES", 10)
    import app.image_utils as iu

    data = _zip("content.xml", f'<o xmlns:text="{T}"><text:p>long enough text</text:p></o>')
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with pytest.raises(DocumentRefusedError, match="too large"):
            iu._read_zip_part(zf, "content.xml", max_bytes=10)
    # Malformed XML is unreadable, not a policy refusal.
    with pytest.raises(ValueError) as err:
        extract_odt_text(_zip("content.xml", "<unclosed"))
    assert not isinstance(err.value, DocumentRefusedError)
