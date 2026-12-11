from app.anti_spam import normalize_text, fingerprint_parts, similar


def test_normalize_collapses_and_lowercases():
    assert normalize_text("  Hello   WORLD\n\n") == "hello world"


def test_fingerprint_uses_text_when_present():
    assert fingerprint_parts("Free Nitro!!", [], []) == "free nitro!!"


def test_fingerprint_hashes_links_when_no_text():
    fp = fingerprint_parts("", [], ["http://evil.example/x"])
    assert fp.startswith("h:")
    # Same links -> same fingerprint, order-independent
    assert fingerprint_parts("", [], ["http://evil.example/x"]) == fp


def test_fingerprint_empty_is_empty():
    assert fingerprint_parts("", [], []) == ""


def test_similar_identical_text():
    assert similar("free nitro", "free nitro") == 1.0


def test_similar_hash_fingerprints_exact_only():
    a = fingerprint_parts("", [], ["http://evil.example/x"])
    b = fingerprint_parts("", [], ["http://evil.example/y"])
    assert similar(a, a) == 1.0
    assert similar(a, b) == 0.0
