"""pypdf 7 compatibility: abbreviated filter names in regular streams.

pypdf 7.0.0 removed the abbreviated filter names (``/Fl``, ``/A85`` and so
on) and raises ``DeprecationError`` when it meets one, even in a regular
content stream. Real PDFs use them there, and pypdf 6 read them, so without
this a PDF that read before the upgrade is refused (upstream py-pdf/pypdf
issue 4371; the fix, PR 4622, maps the names when a stream is read and is
not released yet).

``install()`` wraps ``pypdf.filters.decode_stream_data``, the one function
every stream decode goes through (``StreamObject.get_data`` imports it at
call time), so the wrapper covers every reader that opens a PDF. Before
decoding it rewrites an abbreviated name in the stream's ``/Filter`` to the
full name, the same mapping PDF 2.0 gives for inline images. Nothing else
changes: an unknown filter is still refused by pypdf as before, and so is any
other problem with the file.

Remove this module once a pypdf release at or above the security floor in
``requirements.txt`` includes the upstream fix.
"""

from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

# PDF 32000-2 table 92: the abbreviations defined for stream filters.
_FULL_FILTER_NAMES = {
    "/AHx": "/ASCIIHexDecode",
    "/A85": "/ASCII85Decode",
    "/LZW": "/LZWDecode",
    "/Fl": "/FlateDecode",
    "/RL": "/RunLengthDecode",
    "/CCF": "/CCITTFaxDecode",
    "/DCT": "/DCTDecode",
}

_lock = threading.Lock()
_installed = False


def _expand_filter_names(stream) -> None:
    """Rewrite abbreviated names in ``stream``'s /Filter, in place."""
    from pypdf.generic import ArrayObject, NameObject  # noqa: PLC0415

    key = NameObject("/Filter")
    filters = stream.get(key)
    if filters is None:
        return
    filters = filters.get_object()
    if isinstance(filters, ArrayObject):
        names = [f.get_object() for f in filters]
        if any(str(n) in _FULL_FILTER_NAMES for n in names):
            stream[key] = ArrayObject(
                NameObject(_FULL_FILTER_NAMES.get(str(n), str(n))) for n in names
            )
    elif str(filters) in _FULL_FILTER_NAMES:
        stream[key] = NameObject(_FULL_FILTER_NAMES[str(filters)])


def install() -> None:
    """Install the wrapper once per process. Safe to call from any thread,
    and a no-op when pypdf is missing (callers already handle that)."""
    global _installed
    if _installed:
        return
    with _lock:
        if _installed:
            return
        try:
            import pypdf.filters as filters  # noqa: PLC0415
        except ImportError:
            return
        original = filters.decode_stream_data

        def decode_stream_data(stream):
            try:
                _expand_filter_names(stream)
            except Exception:  # never fail a decode the original might handle
                log.debug("Could not expand PDF filter names", exc_info=True)
            return original(stream)

        decode_stream_data.__wrapped__ = original  # type: ignore[attr-defined]
        filters.decode_stream_data = decode_stream_data
        _installed = True
