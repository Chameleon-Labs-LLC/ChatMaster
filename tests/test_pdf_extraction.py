"""PDF text extraction in create_document_content goes through pypdf.

PyPDF2 was replaced by its successor pypdf (#101). Reader errors in that
path are swallowed and turned into fallback output, so a broken import or
an API change would pass the rest of the suite silently while non-vision
OpenAI models lost PDF content. These tests feed real PDF bytes through
the public function and check the extracted text.
"""

from app.image_utils import create_document_content


def _minimal_pdf(text: str | None) -> bytes:
    """Build a one-page PDF with correct xref offsets.

    With ``text`` the page draws it in Helvetica; with ``None`` the page
    has no content stream, so there is nothing to extract.
    """
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    ]
    if text is None:
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] >>"
        )
    else:
        stream = f"BT /F1 12 Tf 20 50 Td ({text}) Tj ET".encode("latin-1")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream"
        )
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_pypdf_is_the_installed_reader():
    # The import create_document_content performs lazily; a missing module
    # would otherwise only surface as an info-level log line.
    from pypdf import PdfReader  # noqa: F401


def test_non_vision_openai_model_gets_extracted_pdf_text():
    pdf = _minimal_pdf("Hello pypdf")

    content = create_document_content(
        pdf, "application/pdf", "note.pdf", provider="openai/gpt-3.5-turbo"
    )

    assert content["type"] == "text"
    assert "**PDF: note.pdf**" in content["text"]
    assert "--- Page 1 ---" in content["text"]
    assert "Hello pypdf" in content["text"]
    assert "Could not extract text" not in content["text"]


def test_unknown_provider_prefers_extracted_pdf_text():
    pdf = _minimal_pdf("Shared across providers")

    content = create_document_content(
        pdf, "application/pdf", "note.pdf", provider="mistral/mistral-large"
    )

    assert content["type"] == "text"
    assert "Shared across providers" in content["text"]


def test_pdf_without_text_falls_back_to_guidance_for_non_vision_openai():
    pdf = _minimal_pdf(None)

    content = create_document_content(
        pdf, "application/pdf", "scan.pdf", provider="openai/gpt-3.5-turbo"
    )

    assert content["type"] == "text"
    assert "Could not extract text" in content["text"]
