"""File and attachment utilities for multimodal LLM support (images, PDFs, documents)."""
import base64
import logging
import mimetypes
from pathlib import Path
from typing import Optional, Tuple

import aiohttp

log = logging.getLogger("file_utils")

# Initialize mimetypes
if not mimetypes.inited:
    mimetypes.init()

# Supported image MIME types for vision models
SUPPORTED_IMAGE_TYPES = {
    'image/png', 'image/jpeg', 'image/jpg', 'image/gif',
    'image/webp', 'image/bmp', 'image/tiff'
}

# Supported document MIME types (PDFs and text files)
SUPPORTED_DOCUMENT_TYPES = {
    'application/pdf',
    'text/plain',
    'text/markdown',
    'text/csv',
    'text/html',
    'text/xml',
    'application/json',
    'application/xml',
    # Code files
    'text/x-python',
    'text/x-javascript',
    'text/x-java',
    'text/x-c',
    'text/x-c++',
    'text/x-csharp',
    'text/x-ruby',
    'text/x-go',
    'text/x-rust',
    'text/x-typescript',
    # Office document formats (ZIP-based XML)
    'application/vnd.oasis.opendocument.text',                                      # .odt
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',       # .docx
}

# Maximum file size in bytes (20MB for images, 10MB for documents)
MAX_IMAGE_SIZE = 20 * 1024 * 1024
MAX_DOCUMENT_SIZE = 10 * 1024 * 1024


def get_mime_type(filename: str) -> str:
    """
    Detect the MIME type of a file from its name/extension.

    Args:
        filename: Filename or path to check

    Returns:
        MIME type string (e.g., 'image/png', 'application/pdf', 'text/plain')
    """
    # Get MIME type from file extension
    mime_type, _ = mimetypes.guess_type(filename)

    # If detection failed, try manual mapping
    if not mime_type:
        ext = Path(filename).suffix.lower()
        mime_map = {
            # Images
            '.png': 'image/png',
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.gif': 'image/gif',
            '.bmp': 'image/bmp',
            '.webp': 'image/webp',
            '.tiff': 'image/tiff',
            '.tif': 'image/tiff',
            # Documents
            '.pdf': 'application/pdf',
            '.txt': 'text/plain',
            '.md': 'text/markdown',
            '.csv': 'text/csv',
            '.json': 'application/json',
            '.xml': 'application/xml',
            '.html': 'text/html',
            '.htm': 'text/html',
            # Code files
            '.py': 'text/x-python',
            '.js': 'text/x-javascript',
            '.ts': 'text/x-typescript',
            '.java': 'text/x-java',
            '.c': 'text/x-c',
            '.cpp': 'text/x-c++',
            '.cs': 'text/x-csharp',
            '.rb': 'text/x-ruby',
            '.go': 'text/x-go',
            '.rs': 'text/x-rust',
            # Office documents
            '.odt': 'application/vnd.oasis.opendocument.text',
            '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        }
        mime_type = mime_map.get(ext, 'application/octet-stream')

    return mime_type


# Human-readable labels for supported file categories, derived from the sets above.
# Maps MIME type to (display_name, category).  Categories: "image", "document", "code"
_MIME_LABELS = {
    # Images
    'image/png': ('PNG', 'image'),
    'image/jpeg': ('JPEG', 'image'),
    'image/jpg': ('JPEG', 'image'),
    'image/gif': ('GIF', 'image'),
    'image/webp': ('WebP', 'image'),
    'image/bmp': ('BMP', 'image'),
    'image/tiff': ('TIFF', 'image'),
    # Documents
    'application/pdf': ('PDF', 'document'),
    'application/vnd.oasis.opendocument.text': ('ODT', 'document'),
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ('DOCX', 'document'),
    'text/plain': ('TXT', 'document'),
    'text/markdown': ('MD', 'document'),
    'text/csv': ('CSV', 'document'),
    'text/html': ('HTML', 'document'),
    'text/xml': ('XML', 'document'),
    'application/json': ('JSON', 'document'),
    'application/xml': ('XML', 'document'),
    # Code
    'text/x-python': ('.py', 'code'),
    'text/x-javascript': ('.js', 'code'),
    'text/x-typescript': ('.ts', 'code'),
    'text/x-java': ('.java', 'code'),
    'text/x-c': ('.c', 'code'),
    'text/x-c++': ('.cpp', 'code'),
    'text/x-csharp': ('.cs', 'code'),
    'text/x-ruby': ('.rb', 'code'),
    'text/x-go': ('.go', 'code'),
    'text/x-rust': ('.rs', 'code'),
}


def get_supported_formats_text() -> str:
    """Build a human-readable summary of all supported file types from the actual sets.

    Returns something like:
        "Images: PNG, JPEG, GIF, WebP, BMP, TIFF | Documents: PDF, ODT, DOCX, TXT, MD, JSON, CSV | Code: .py, .js, .ts, ..."
    """
    images, documents, code = [], [], []
    seen = set()
    for mime in SUPPORTED_IMAGE_TYPES | SUPPORTED_DOCUMENT_TYPES:
        label, category = _MIME_LABELS.get(mime, (None, None))
        if not label or label in seen:
            continue
        seen.add(label)
        if category == 'image':
            images.append(label)
        elif category == 'document':
            documents.append(label)
        elif category == 'code':
            code.append(label)
    parts = []
    if images:
        parts.append(f"Images: {', '.join(sorted(images))}")
    if documents:
        parts.append(f"Documents: {', '.join(sorted(documents))}")
    if code:
        parts.append(f"Code: {', '.join(sorted(code))}")
    return " | ".join(parts)


def is_supported_image(mime_type: str) -> bool:
    """
    Check if the MIME type is a supported image format for vision models.

    Args:
        mime_type: MIME type string to check

    Returns:
        True if supported, False otherwise
    """
    return mime_type.lower() in SUPPORTED_IMAGE_TYPES


def is_supported_document(mime_type: str) -> bool:
    """
    Check if the MIME type is a supported document format (PDF, text, code).

    Args:
        mime_type: MIME type string to check

    Returns:
        True if supported, False otherwise
    """
    mime_lower = mime_type.lower()
    # Check exact match or prefix match for text/* types
    return mime_lower in SUPPORTED_DOCUMENT_TYPES or mime_lower.startswith('text/')


def is_supported_file(mime_type: str) -> bool:
    """
    Check if the MIME type is any supported file format (image or document).

    Args:
        mime_type: MIME type string to check

    Returns:
        True if supported, False otherwise
    """
    return is_supported_image(mime_type) or is_supported_document(mime_type)


async def download_attachment(url: str, max_size: int = MAX_IMAGE_SIZE) -> Tuple[Optional[bytes], Optional[str]]:
    """
    Download an attachment from a URL.

    Args:
        url: URL to download from
        max_size: Maximum allowed file size in bytes

    Returns:
        Tuple of (file_data, error_message)
        - file_data is None if download failed
        - error_message is None if successful
    """
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    return None, f"Download failed with status {resp.status}"

                # Check content length
                content_length = resp.headers.get('Content-Length')
                if content_length and int(content_length) > max_size:
                    return None, f"File too large: {int(content_length)} bytes (max {max_size})"

                # Download with size limit
                data = bytearray()
                async for chunk in resp.content.iter_chunked(8192):
                    data.extend(chunk)
                    if len(data) > max_size:
                        return None, f"File too large: exceeded {max_size} bytes during download"

                return bytes(data), None

    except aiohttp.ClientError as e:
        log.error(f"Failed to download attachment: {e}")
        return None, f"Download error ({type(e).__name__})"
    except Exception as e:
        log.error(f"Unexpected error downloading attachment: {e}")
        return None, f"Download failed ({type(e).__name__})"


def encode_image_base64(image_data: bytes) -> str:
    """
    Encode image bytes to base64 string.

    Args:
        image_data: Raw image bytes

    Returns:
        Base64-encoded string
    """
    return base64.b64encode(image_data).decode('utf-8')


def create_image_content(image_data: bytes, mime_type: str, text: Optional[str] = None) -> dict:
    """
    Create a multimodal message content array for litellm with image and optional text.

    Args:
        image_data: Raw image bytes
        mime_type: MIME type of the image
        text: Optional text prompt to accompany the image

    Returns:
        Content dict with text and image_url elements
    """
    image_base64 = encode_image_base64(image_data)

    content = []

    # Add text if provided
    if text:
        content.append({
            "type": "text",
            "text": text
        })

    # Add image
    content.append({
        "type": "image_url",
        "image_url": {
            "url": f"data:{mime_type};base64,{image_base64}"
        }
    })

    return content


# Office XML parts are parsed from user uploads (Discord attachments).
# Neither ODT nor DOCX needs a DTD, so a part that declares one is refused:
# that rules out entity-expansion bombs and external entities whatever the
# expat version. The member is read with a size cap, so a small zip cannot
# inflate into gigabytes.
_MAX_XML_PART_BYTES = 50 * 1024 * 1024


class DocumentRefusedError(ValueError):
    """An uploaded document was refused by policy, not merely unreadable: a
    part declares a DTD, or is larger than the size cap. Its message is safe
    to show; reading the same bytes again fails the same way (ops #136)."""


def _read_zip_part(zf, name: str, max_bytes: int = _MAX_XML_PART_BYTES) -> bytes:
    """Read one member of an uploaded zip, refusing ones over ``max_bytes``
    (checked against the declared size and again while reading)."""
    info = zf.getinfo(name)
    if info.file_size > max_bytes:
        raise DocumentRefusedError(f"{name} is too large ({info.file_size:,} bytes)")
    with zf.open(info) as fh:
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise DocumentRefusedError(f"{name} is larger than {max_bytes:,} bytes")
    return data


def _parse_untrusted_xml(data: bytes):
    """ElementTree root of an uploaded XML part; DTDs are refused.

    Expat itself screens the part first: it decodes by the BOM and encoding
    declaration (a raw-bytes search would miss UTF-16, for one), and the
    doctype handler aborts the parse before any entity can be declared or
    expanded. Declaration-like text inside a comment or CDATA section is
    only text to expat, so such a document still parses.
    """
    import xml.etree.ElementTree as ET
    from xml.parsers import expat

    def refuse(*_args):
        raise DocumentRefusedError("document declares a DTD; refusing to parse it")

    screen = expat.ParserCreate()
    screen.StartDoctypeDeclHandler = refuse
    screen.EntityDeclHandler = refuse
    screen.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        screen.Parse(data, True)
    except expat.ExpatError as e:
        raise ValueError(f"malformed XML: {e}") from e
    return ET.fromstring(data)


def _unreadable_document_reason(error: Exception) -> str:
    """Why an ODT/DOCX could not be read, in words safe to show. A policy
    refusal gives its own message; anything else (a broken zip, a missing
    part, malformed XML) is reported without the raw error text."""
    if isinstance(error, DocumentRefusedError):
        return str(error)
    return "it could not be read as a document"


def extract_odt_text(file_data: bytes) -> str:
    """Extract plain text from an ODT (OpenDocument Text) file.

    ODT files are ZIP archives containing content.xml with ODF XML markup.
    Text is extracted from <text:p> and <text:h> elements.
    """
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(file_data)) as zf:
        content_xml = _read_zip_part(zf, 'content.xml')

    root = _parse_untrusted_xml(content_xml)
    # ODF namespace for text elements
    ns = {'text': 'urn:oasis:names:tc:opendocument:xmlns:text:1.0'}
    paragraphs = []
    for elem in root.iter():
        if elem.tag in (f"{{{ns['text']}}}p", f"{{{ns['text']}}}h"):
            # Collect all text within the element (including nested spans)
            text = ''.join(elem.itertext()).strip()
            if text:
                paragraphs.append(text)
    return '\n'.join(paragraphs)


def extract_docx_text(file_data: bytes) -> str:
    """Extract plain text from a DOCX (Office Open XML) file.

    DOCX files are ZIP archives containing word/document.xml with OOXML markup.
    Text is extracted from <w:t> elements grouped by <w:p> paragraphs.
    """
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(file_data)) as zf:
        doc_xml = _read_zip_part(zf, 'word/document.xml')

    root = _parse_untrusted_xml(doc_xml)
    # Word namespace
    ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
    paragraphs = []
    for para in root.iter(f"{{{ns['w']}}}p"):
        texts = []
        for t in para.iter(f"{{{ns['w']}}}t"):
            if t.text:
                texts.append(t.text)
        line = ''.join(texts).strip()
        if line:
            paragraphs.append(line)
    return '\n'.join(paragraphs)


def create_document_content(
    file_data: bytes,
    mime_type: str,
    filename: str,
    provider: str = "anthropic",
    max_tokens: int = 12500,
    metadata_only: bool = False
) -> dict:
    """
    Create document content for litellm (PDFs, text files, code).

    For text-based files: Extracts text content
    For PDFs: Sends as base64-encoded document (Claude/Gemini) or text extraction (OpenAI)

    Args:
        file_data: Raw file bytes
        mime_type: MIME type of the file
        filename: Original filename
        provider: LLM provider name (openai, anthropic, google, etc.)
        max_tokens: Maximum tokens to use for text content (default 12500)
        metadata_only: If True, return only file metadata (name, type, size, preview)

    Returns:
        Content dict with either text or document_url element
    """
    mime_lower = mime_type.lower()
    provider_lower = provider.lower()
    file_size = len(file_data)

    # Convert max_tokens to approximate character limit (4 chars per token)
    max_chars = max_tokens * 4

    # Metadata-only mode: return just file info + short preview
    if metadata_only:
        preview = ""
        unreadable = ""  # why an ODT/DOCX could not be read at all
        if mime_lower.startswith('text/') or mime_lower in ('application/json', 'application/xml'):
            try:
                # Get first 500 chars as preview
                preview_text = file_data[:2000].decode('utf-8', errors='replace')
                # Take first 500 chars or first 10 lines, whichever is shorter
                lines = preview_text.split('\n')[:10]
                preview = '\n'.join(lines)[:500]
                if len(file_data) > 2000:
                    preview += "\n[... preview truncated ...]"
            except Exception:
                preview = "(Could not generate preview)"
        elif mime_lower == 'application/vnd.oasis.opendocument.text':
            try:
                full_text = extract_odt_text(file_data)
                preview = full_text[:500]
                if len(full_text) > 500:
                    preview += "\n[... preview truncated ...]"
            except Exception as e:
                unreadable = _unreadable_document_reason(e)
        elif mime_lower == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
            try:
                full_text = extract_docx_text(file_data)
                preview = full_text[:500]
                if len(full_text) > 500:
                    preview += "\n[... preview truncated ...]"
            except Exception as e:
                unreadable = _unreadable_document_reason(e)

        if unreadable:
            # A full read runs the same extraction on the same bytes and
            # fails the same way, so it is not offered (ops #136).
            log.warning("Document %s could not be read: %s", filename, unreadable)
            return {
                "type": "text",
                "text": (
                    f"📄 **File: {filename}**\n"
                    f"- Type: {mime_type}\n"
                    f"- Size: {file_size:,} bytes ({file_size // 1024} KB)\n"
                    f"- This file cannot be read: {unreadable}.\n"
                    f"*(Reading the full file will fail the same way. Ask the user for a "
                    f"different copy: re-saved, or exported as PDF or plain text.)*"
                )
            }

        preview_block = f"- Preview:\n```\n{preview}\n```\n" if preview else ""
        return {
            "type": "text",
            "text": (
                f"📄 **File: {filename}**\n"
                f"- Type: {mime_type}\n"
                f"- Size: {file_size:,} bytes ({file_size // 1024} KB)\n"
                f"{preview_block}"
                f"*(Use 'read full file' or ask about specific parts for complete content)*"
            )
        }

    # Detect provider type from model name
    is_openai = provider_lower.startswith('openai') or provider_lower.startswith('gpt')
    is_claude = 'anthropic' in provider_lower or 'claude' in provider_lower
    is_gemini = 'gemini' in provider_lower or 'google' in provider_lower

    # Check if this is a vision-capable model that supports native PDF input
    # GPT-5, GPT-4o, GPT-4-turbo, o1 support PDFs; older models don't
    is_vision_capable_openai = is_openai and any(x in provider_lower for x in [
        'gpt-5', 'gpt5', 'gpt-4o', 'gpt4o', 'gpt-4-turbo', 'o1', 'o3', 'o4'
    ])

    # For text-based files, extract and send as text
    if mime_lower.startswith('text/') or mime_lower in ('application/json', 'application/xml'):
        try:
            # Try to decode as UTF-8 text
            text_content = file_data.decode('utf-8')
            # Truncate based on max_tokens budget
            if len(text_content) > max_chars:
                text_content = text_content[:max_chars] + f"\n\n[... File content truncated ({len(file_data):,} bytes total, showing first {max_chars:,} chars) ...]"
                log.info(f"Truncated {filename} from {len(file_data)} bytes to {max_chars} chars (budget: {max_tokens} tokens)")
            return {
                "type": "text",
                "text": f"📄 **File: {filename}** ({mime_type}, {file_size:,} bytes)\n```\n{text_content}\n```"
            }
        except UnicodeDecodeError:
            log.warning(f"Failed to decode {filename} as UTF-8, trying latin-1")
            try:
                # Try latin-1 as fallback (accepts all byte values)
                text_content = file_data.decode('latin-1')
                if len(text_content) > max_chars:
                    text_content = text_content[:max_chars] + f"\n\n[... File content truncated ({len(file_data):,} bytes total) ...]"
                return {
                    "type": "text",
                    "text": f"📄 **File: {filename}** ({mime_type}, {file_size:,} bytes)\n```\n{text_content}\n```"
                }
            except Exception as e:
                log.warning(f"Failed to decode {filename}: {e}")
                # Return error message as text
                return {
                    "type": "text",
                    "text": f"📄 **File: {filename}** - Could not decode file content. The file may be binary or use an unsupported encoding."
                }

    # For PDFs and binary documents
    if mime_lower == 'application/pdf':
        # Models that read PDFs natively get the file itself, and the bot
        # never parses it. Text is extracted only for the other models, in
        # a separate, memory-capped process with a time limit
        # (app/pdf_guard.py), so a hostile file cannot exhaust the bot's
        # memory or crash it.
        native_pdf = is_vision_capable_openai or (not is_openai and (is_claude or is_gemini))
        extracted_text = None
        if not native_pdf:
            from app.pdf_guard import PdfRefused, extract_pdf_text
            # Max pages from the token budget (~1000 tokens a page): 3 to 20.
            max_pages = min(max(max_tokens // 1000, 3), 20)
            try:
                result = extract_pdf_text(file_data, max_pages=max_pages, max_chars=max_chars + 1)
            except PdfRefused as refused:
                log.warning("PDF %s was not read: %s", filename, refused.kind)
                return {
                    "type": "text",
                    "text": (
                        f"📄 **PDF: {filename}**\n\n"
                        f"⚠️ This PDF was not read: {refused.user_reason}. "
                        f"Tell the user this in plain words"
                        + (", and that they can try again shortly." if refused.retry
                           else "." if refused.kind == "unavailable"
                           else ", and ask them for a smaller or simpler copy, or for "
                                "the text pasted into the chat.")
                    ),
                }
            text_parts = [f"--- Page {n} ---\n{t}" for n, t in result.pages]
            if text_parts:
                extracted_text = "\n\n".join(text_parts)
                if len(extracted_text) > max_chars:
                    extracted_text = extracted_text[:max_chars] + f"\n\n[... PDF content truncated (showing {len(text_parts)} of {result.total_pages} pages) ...]"
                    log.info(f"Truncated PDF {filename} to {max_chars} chars (budget: {max_tokens} tokens)")

        # Vision-capable OpenAI models (GPT-5, GPT-4o, etc.) support native PDFs
        if is_vision_capable_openai:
            try:
                doc_base64 = base64.b64encode(file_data).decode('utf-8')
                log.info(f"Sending PDF {filename} to {provider} using native file format (vision-capable)")
                return {
                    "type": "file",
                    "file": {
                        "file_data": f"data:application/pdf;base64,{doc_base64}"
                    }
                }
            except Exception as e:
                log.warning(f"Failed to encode PDF as base64 for OpenAI: {e}")
                # Fall back to extracted text
                if extracted_text:
                    return {
                        "type": "text",
                        "text": f"📄 **PDF: {filename}**\n\n{extracted_text}"
                    }
        # Older OpenAI models - use extracted text only
        elif is_openai:
            if extracted_text:
                return {
                    "type": "text",
                    "text": f"📄 **PDF: {filename}**\n\n{extracted_text}"
                }
            else:
                return {
                    "type": "text",
                    "text": f"📄 **PDF: {filename}**\n\n⚠️ Could not extract text from this PDF.\n"
                           f"**Options:**\n"
                           f"- Copy and paste the text from the PDF directly\n"
                           f"- Use a vision-capable model (GPT-5, GPT-4o, Claude, Gemini) for native PDF support\n"
                           f"- Try a different PDF file"
                }

        # Claude/Gemini: try native PDF support via base64
        # litellm expects "file" type with "file_data" for PDFs (not image_url)
        if is_claude or is_gemini:
            try:
                doc_base64 = base64.b64encode(file_data).decode('utf-8')
                log.info(f"Sending PDF {filename} to {provider} using native file format")
                return {
                    "type": "file",
                    "file": {
                        "file_data": f"data:application/pdf;base64,{doc_base64}"
                    }
                }
            except Exception as e:
                log.warning(f"Failed to encode PDF as base64: {e}")
                # Fall back to extracted text
                if extracted_text:
                    return {
                        "type": "text",
                        "text": f"📄 **PDF: {filename}**\n\n{extracted_text}"
                    }

        # Unknown provider - try extracted text first (safest option)
        if extracted_text:
            log.info(f"Using extracted text for PDF {filename} with provider {provider}")
            return {
                "type": "text",
                "text": f"📄 **PDF: {filename}**\n\n{extracted_text}"
            }

        # Last resort for unknown providers: try file format anyway
        try:
            doc_base64 = base64.b64encode(file_data).decode('utf-8')
            log.info(f"Attempting file format for PDF {filename} with unknown provider {provider}")
            return {
                "type": "file",
                "file": {
                    "file_data": f"data:application/pdf;base64,{doc_base64}"
                }
            }
        except Exception as e:
            log.warning("Could not process PDF %s: %s", filename, e, exc_info=True)
            return {
                "type": "text",
                "text": f"📄 **PDF: {filename}** - Could not process this PDF file ({type(e).__name__})."
            }

    # For ODT documents: extract text content
    if mime_lower == 'application/vnd.oasis.opendocument.text':
        try:
            text_content = extract_odt_text(file_data)
            if not text_content:
                return {
                    "type": "text",
                    "text": f"📄 **Document: {filename}** - The document appears to be empty."
                }
            if len(text_content) > max_chars:
                text_content = text_content[:max_chars] + f"\n\n[... Document content truncated ({file_size:,} bytes total, showing first {max_chars:,} chars) ...]"
                log.info(f"Truncated ODT {filename} to {max_chars} chars (budget: {max_tokens} tokens)")
            return {
                "type": "text",
                "text": f"📄 **Document: {filename}**\n\n{text_content}"
            }
        except Exception as e:
            log.warning(f"Failed to extract ODT text from {filename}: {e}")
            return {
                "type": "text",
                "text": f"📄 **Document: {filename}** - Could not extract text from this ODT file ({type(e).__name__})."
            }

    # For DOCX documents: extract text content
    if mime_lower == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
        try:
            text_content = extract_docx_text(file_data)
            if not text_content:
                return {
                    "type": "text",
                    "text": f"📄 **Document: {filename}** - The document appears to be empty."
                }
            if len(text_content) > max_chars:
                text_content = text_content[:max_chars] + f"\n\n[... Document content truncated ({file_size:,} bytes total, showing first {max_chars:,} chars) ...]"
                log.info(f"Truncated DOCX {filename} to {max_chars} chars (budget: {max_tokens} tokens)")
            return {
                "type": "text",
                "text": f"📄 **Document: {filename}**\n\n{text_content}"
            }
        except Exception as e:
            log.warning(f"Failed to extract DOCX text from {filename}: {e}")
            return {
                "type": "text",
                "text": f"📄 **Document: {filename}** - Could not extract text from this DOCX file ({type(e).__name__})."
            }

    # Fallback for other binary files: try as text, otherwise return error message
    try:
        text_content = file_data.decode('utf-8')
        if len(text_content) > 50000:
            text_content = text_content[:50000] + "\n\n[... File content truncated due to size ...]"
        return {
            "type": "text",
            "text": f"📄 **File: {filename}**\n```\n{text_content}\n```"
        }
    except UnicodeDecodeError:
        # For binary files that aren't PDFs or images, return helpful error
        file_ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'unknown'
        return {
            "type": "text",
            "text": f"📄 **File: {filename}**\n\n⚠️ This file type (.{file_ext}) cannot be read as text.\n"
                   f"**Supported:** {get_supported_formats_text()}"
        }
