"""Uploaded DOCX/ODT parts and the DB rebuild script's identifier quoting.

Snyk Code triage, 2026-12-06: python/InsecureXmlParser (app/image_utils.py)
and python/Sqli (Scripts/rebuild_db.py).
"""
from __future__ import annotations

import importlib.util
import io
import sqlite3
import zipfile
from pathlib import Path

import pytest

from app import image_utils
from app.image_utils import extract_docx_text, extract_odt_text

ROOT = Path(__file__).resolve().parent.parent
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
T_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"


def _zip(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, data)
    return buf.getvalue()


def _docx(body: str, prolog: str = "") -> bytes:
    xml = (
        f'<?xml version="1.0"?>{prolog}<w:document xmlns:w="{W_NS}"><w:body>'
        f"{body}</w:body></w:document>"
    )
    return _zip("word/document.xml", xml.encode())


def test_docx_text_still_extracted():
    data = _docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p><w:p><w:r><w:t>World</w:t></w:r></w:p>")
    assert extract_docx_text(data) == "Hello\nWorld"


def test_odt_text_still_extracted():
    xml = f'<?xml version="1.0"?><office xmlns:text="{T_NS}"><text:p>Hi there</text:p></office>'
    assert extract_odt_text(_zip("content.xml", xml.encode())) == "Hi there"


@pytest.mark.parametrize("prolog", [
    '<!DOCTYPE w:document [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>',
    '<!doctype x SYSTEM "file:///etc/passwd">',
    '<!ENTITY x "y">',
])
def test_dtd_is_refused(prolog):
    # A bare <!ENTITY> outside a DOCTYPE is not well-formed XML: refused too.
    with pytest.raises(ValueError, match="DTD|malformed XML"):
        extract_docx_text(_docx("<w:p><w:r><w:t>&b;</w:t></w:r></w:p>", prolog))


@pytest.mark.parametrize("body", [
    "<w:p><w:r><w:t><![CDATA[<!DOCTYPE html> and <!ENTITY x>]]></w:t></w:r></w:p>",
    "<!-- <!DOCTYPE x [<!ENTITY y 'z'>]> --><w:p><w:r><w:t>&lt;!DOCTYPE html&gt;</w:t></w:r></w:p>",
])
def test_declaration_text_in_cdata_or_comment_still_parses(body):
    text = extract_docx_text(_docx(body))
    assert "<!DOCTYPE html>" in text


def _utf16_docx(body: str, prolog: str = "") -> bytes:
    xml = (
        f'<?xml version="1.0" encoding="UTF-16"?>{prolog}<w:document xmlns:w="{W_NS}">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return _zip("word/document.xml", xml.encode("utf-16"))  # BOM + UTF-16LE


def test_utf16_dtd_is_refused():
    # In UTF-16 every other byte is NUL, so a raw-bytes search misses it.
    prolog = '<!DOCTYPE w:document [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;">]>'
    with pytest.raises(ValueError, match="DTD"):
        extract_docx_text(_utf16_docx("<w:p><w:r><w:t>&b;</w:t></w:r></w:p>", prolog))


def test_utf16_document_without_dtd_still_parses():
    assert extract_docx_text(_utf16_docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p>")) == "Hello"


def test_oversized_part_is_refused():
    big = _docx("<w:p><w:r><w:t>" + "x" * 5000 + "</w:t></w:r></w:p>")
    with zipfile.ZipFile(io.BytesIO(big)) as zf:
        with pytest.raises(ValueError, match="too large"):
            image_utils._read_zip_part(zf, "word/document.xml", max_bytes=1000)


def test_lying_declared_size_is_caught_while_reading():
    class _Info:
        file_size = 10  # declares 10 bytes

    class _Zip:
        def getinfo(self, name):
            return _Info()

        def open(self, info):
            return io.BytesIO(b"y" * 5000)  # inflates to 5000

    with pytest.raises(ValueError, match="larger than"):
        image_utils._read_zip_part(_Zip(), "content.xml", max_bytes=100)


def _rebuild_module():
    spec = importlib.util.spec_from_file_location("rebuild_db", ROOT / "Scripts" / "rebuild_db.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_qident_doubles_quotes():
    q = _rebuild_module().qident
    assert q("plain") == '"plain"'
    assert q('a"b') == '"a""b"'


def test_rebuild_copies_a_table_whose_name_has_a_quote(tmp_path, monkeypatch):
    src = tmp_path / "src.sqlite3"
    out = tmp_path / "out.sqlite3"
    con = sqlite3.connect(src)
    con.execute('CREATE TABLE "we""ird" ("co""l" TEXT)')
    con.execute('INSERT INTO "we""ird" VALUES (?)', ("value",))
    con.commit()
    con.close()
    mod = _rebuild_module()
    monkeypatch.setattr("sys.argv", ["rebuild_db.py", str(src), str(out)])
    try:
        mod.main()
    except SystemExit as e:
        assert not e.code
    con = sqlite3.connect(out)
    assert con.execute('SELECT "co""l" FROM "we""ird"').fetchall() == [("value",)]
    con.close()
