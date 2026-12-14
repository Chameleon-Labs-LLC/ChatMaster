"""Python symbol extraction: same output as before, in linear time (ops issue 139)."""
import ast
import time

from app.repo_parsers import (
    _extract_python_class,
    _extract_python_function,
    extract_python_symbols,
)


def _reference_symbols(content):
    """The extraction as it was before the fix: one extra tree walk per function."""
    tree = ast.parse(content)

    def is_method(node):
        return any(
            isinstance(parent, ast.ClassDef) and node in parent.body
            for parent in ast.walk(tree)
        )

    symbols = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            symbols.append(_extract_python_class(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not is_method(node):
                symbols.append(_extract_python_function(node))
    return symbols


SAMPLE = '''
def top(a, b):
    """Top-level."""
    def inner(x):
        return x
    return inner(a)


async def top_async():
    pass


class Outer:
    """A class."""

    def method(self):
        def helper():
            pass
        return helper

    async def amethod(self, n):
        pass

    class Nested:
        def nested_method(self):
            pass

    if True:
        def conditional(self):
            pass


def factory():
    class Local:
        def local_method(self):
            pass
    return Local
'''


def test_python_symbols_match_the_previous_extraction():
    symbols = extract_python_symbols(SAMPLE, "sample.py")
    assert symbols == _reference_symbols(SAMPLE)


def test_python_symbols_shape():
    symbols = extract_python_symbols(SAMPLE, "sample.py")
    functions = [s["name"] for s in symbols if s["type"] == "function"]
    classes = {s["name"]: [m["qualified_name"] for m in s["methods"]] for s in symbols if s["type"] == "class"}
    # Direct class members are methods; everything else is reported as a function.
    assert sorted(functions) == ["conditional", "factory", "helper", "inner", "top", "top_async"]
    assert classes == {
        "Outer": ["Outer.method", "Outer.amethod"],
        "Nested": ["Nested.nested_method"],
        "Local": ["Local.local_method"],
    }
    assert all(s["type"] != "method" for s in symbols)


def test_python_symbols_syntax_error_returns_nothing():
    assert extract_python_symbols("def broken(:\n", "bad.py") == []


def test_python_symbol_extraction_is_linear_on_a_large_file():
    # 5,000 functions took minutes with one tree walk per function.
    content = "\n".join(f"def f{i}(a, b):\n    return a + b + {i}\n" for i in range(5000))
    started = time.perf_counter()
    symbols = extract_python_symbols(content, "big.py")
    elapsed = time.perf_counter() - started
    assert len(symbols) == 5000
    assert elapsed < 5, f"extraction took {elapsed:.2f}s"
