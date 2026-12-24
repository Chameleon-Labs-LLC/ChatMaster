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
    """Rewrite abbreviated names in ``stream``'s /Filter, in place.

    Changes only what pypdf itself compares by name, so nothing reaches the
    decoder that pypdf would not otherwise have decoded:
    - an empty stream is left alone (pypdf returns it undecoded);
    - only ``NameObject`` values are rewritten; strings, numbers, nulls
      and references stay exactly as they were;
    - array entries are never resolved: pypdf compares them as written, so
      an indirect entry is not a filter name to it either;
    - an array longer than pypdf's filter limit is left for pypdf to refuse,
      before any of its entries is touched (PR 136 council).
    """
    from pypdf._configuration import get_configuration  # noqa: PLC0415
    from pypdf.generic import ArrayObject, IndirectObject, NameObject  # noqa: PLC0415

    if not getattr(stream, "_data", None):
        return
    key = NameObject("/Filter")
    filters = stream.get(key)
    if isinstance(filters, IndirectObject):
        filters = filters.get_object()  # pypdf resolves this one too
    if isinstance(filters, NameObject):
        if filters in _FULL_FILTER_NAMES:
            stream[key] = NameObject(_FULL_FILTER_NAMES[filters])
    elif isinstance(filters, ArrayObject):
        if len(filters) > get_configuration().stream_filters_maximum_length:
            return
        if any(isinstance(f, NameObject) and f in _FULL_FILTER_NAMES for f in filters):
            stream[key] = ArrayObject(
                NameObject(_FULL_FILTER_NAMES[f])
                if isinstance(f, NameObject) and f in _FULL_FILTER_NAMES else f
                for f in filters
            )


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
