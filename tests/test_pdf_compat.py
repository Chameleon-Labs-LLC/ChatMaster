"""pypdf 7 refuses abbreviated filter names (/Fl, /A85) in regular streams;
app.pdf_compat maps them to the full names so those PDFs still read
(upstream py-pdf/pypdf issue 4371)."""

import base64
import io
import zlib

import pytest

pypdf = pytest.importorskip("pypdf")

from app import pdf_compat  # noqa: E402
from app.tools import _attachment_text  # noqa: E402

TEXT = "Filter name check. The code word is PERIWINKLE."


def _pdf(filter_entry: bytes, encode) -> bytes:
    """A one-page PDF whose content stream uses ``filter_entry``."""
    content = encode(f"BT /F1 18 Tf 72 720 Td ({TEXT}) Tj ET".encode())
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d /Filter %s >>\nstream\n" % (len(content), filter_entry)
        + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _a85_flate(data: bytes) -> bytes:
    return base64.a85encode(zlib.compress(data), adobe=False) + b"~>"


CASES = {
    "Fl": (b"/Fl", zlib.compress),
    "array Fl": (b"[/Fl]", zlib.compress),
    "A85 then Fl": (b"[/A85 /Fl]", _a85_flate),
    "full name": (b"/FlateDecode", zlib.compress),
}


@pytest.mark.parametrize("name", list(CASES))
def test_attachment_reader_reads_abbreviated_filter_names(name):
    entry, encode = CASES[name]
    text, note = _attachment_text("check.pdf", _pdf(entry, encode), "application/pdf")
    assert TEXT in text
    assert note == ""


@pytest.mark.parametrize("name", list(CASES))
def test_any_reader_reads_them_once_installed(name):
    """The wrapper sits under every reader, not only the attachment tool
    (app/image_utils.py builds its own PdfReader)."""
    pdf_compat.install()
    entry, encode = CASES[name]
    reader = pypdf.PdfReader(io.BytesIO(_pdf(entry, encode)))
    assert TEXT in reader.pages[0].extract_text()


def test_without_the_wrapper_pypdf_7_refuses_them():
    """Why the wrapper exists. Once a pypdf release reads /Fl on its own
    this skips, and says so: remove app/pdf_compat.py when the floor in
    requirements.txt reaches that release (not before, or an environment
    still on an older 7.x would refuse these PDFs again)."""
    import pypdf.filters as filters

    if int(pypdf.__version__.split(".")[0]) < 7:
        pytest.skip("pypdf 6 read abbreviated names itself")
    pdf_compat.install()
    original = filters.decode_stream_data.__wrapped__
    reader = pypdf.PdfReader(io.BytesIO(_pdf(b"/Fl", zlib.compress)))
    stream = reader.get_object(4)  # the raw content stream, not yet decoded
    assert stream["/Filter"] == "/Fl"
    try:
        original(stream)
    except pypdf.errors.DeprecationError:
        return
    pytest.skip(f"pypdf {pypdf.__version__} reads /Fl itself; see app/pdf_compat.py")


def test_an_unknown_filter_is_still_refused():
    with pytest.raises(Exception, match="(?i)cannot be read|no text"):
        _attachment_text("check.pdf", _pdf(b"/Nope", zlib.compress), "application/pdf")


def test_install_is_idempotent():
    import pypdf.filters as filters

    pdf_compat.install()
    first = filters.decode_stream_data
    pdf_compat.install()
    assert filters.decode_stream_data is first
    assert not hasattr(first.__wrapped__, "__wrapped__")


@pytest.fixture
def fresh_wrapper(monkeypatch):
    """pypdf without the wrapper, as in a new process, restored afterwards."""
    import pypdf.filters as filters

    pdf_compat.install()
    monkeypatch.setattr(filters, "decode_stream_data", filters.decode_stream_data.__wrapped__)
    monkeypatch.setattr(pdf_compat, "_installed", False)


def test_image_utils_installs_the_wrapper_itself(fresh_wrapper):
    """create_document_content may run before the attachment tool ever has,
    so it must install the wrapper on its own (PR 136 council)."""
    from app.image_utils import create_document_content

    content = create_document_content(
        _pdf(b"/Fl", zlib.compress), "application/pdf", "check.pdf",
        provider="openai/gpt-3.5-turbo",
    )
    assert TEXT in content["text"]


def _stream(filter_value):
    from pypdf.generic import NameObject, StreamObject

    stream = StreamObject()
    stream._data = b"x"
    stream[NameObject("/Filter")] = filter_value
    return stream


def test_only_names_are_rewritten():
    """Strings, numbers, nulls and references beside a name stay as they
    were; a string that spells a name is not a name (PR 136 council)."""
    from pypdf.generic import (ArrayObject, IndirectObject, NameObject, NullObject,
                               NumberObject, TextStringObject)

    ref = IndirectObject(9, 0, None)
    stream = _stream(ArrayObject([NameObject("/Fl"), NumberObject(123), NullObject(),
                                  TextStringObject("/Fl"), ref]))
    pdf_compat._expand_filter_names(stream)
    out = stream["/Filter"]
    assert out[0] == "/FlateDecode" and isinstance(out[0], NameObject)
    assert out[1] == 123 and isinstance(out[1], NumberObject)
    assert isinstance(out[2], NullObject)
    assert out[3] == "/Fl" and isinstance(out[3], TextStringObject)
    assert out[4] is ref

    single = _stream(TextStringObject("/Fl"))
    pdf_compat._expand_filter_names(single)
    assert isinstance(single["/Filter"], TextStringObject)


def test_entries_are_never_resolved(monkeypatch):
    """An array entry is compared as written, never fetched; an array over
    pypdf's filter limit is left for pypdf to refuse (PR 136 council)."""
    from pypdf.generic import ArrayObject, IndirectObject, NameObject

    class Boom(IndirectObject):
        def get_object(self):
            raise AssertionError("an array entry was resolved")

    limit = pypdf.get_configuration().stream_filters_maximum_length
    short = _stream(ArrayObject([NameObject("/Fl"), Boom(1, 0, None)]))
    pdf_compat._expand_filter_names(short)
    assert short["/Filter"][0] == "/FlateDecode"

    long = _stream(ArrayObject([NameObject("/Fl")] * (limit + 1)))
    pdf_compat._expand_filter_names(long)
    assert long["/Filter"][0] == "/Fl"


def test_an_empty_stream_is_left_alone():
    from pypdf.generic import NameObject

    stream = _stream(NameObject("/Fl"))
    stream._data = b""
    pdf_compat._expand_filter_names(stream)
    assert stream["/Filter"] == "/Fl"
