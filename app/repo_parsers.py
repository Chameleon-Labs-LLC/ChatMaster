"""Symbol extraction utilities for repository indexing.

Extracts functions, classes, methods, and docstrings from code files
in various programming languages.

Supported languages:
- Python (using ast module)
- JavaScript/TypeScript (using regex patterns)
- C# (using regex patterns)
- C/C++ (brace-aware scan: functions, K&R definitions, structs, unions,
  enums, typedefs, classes with their methods, #define macros, and
  prototypes in header files)
- Assembly (MASM/TASM/NASM/GAS: PROC blocks, labels, macros, EQU constants,
  STRUC blocks)
"""
from __future__ import annotations

import ast
import logging
import re
from bisect import bisect_right
from typing import Any, Dict, List, Optional

log = logging.getLogger("llm.repo_parsers")


def extract_symbols(
    content: str, language: Optional[str], file_path: str
) -> List[Dict[str, Any]]:
    """Extract symbols from code content.

    Args:
        content: File content
        language: Programming language
        file_path: File path for logging

    Returns:
        List of symbol dictionaries with keys:
        - type: 'function', 'class', 'method', 'macro'
        - name: Symbol name
        - qualified_name: Full qualified name (e.g., 'ClassName.method_name')
        - line_start: Starting line number
        - line_end: Ending line number
        - signature: Function/method signature
        - docstring: Docstring or comment
    """
    if language == "python":
        return extract_python_symbols(content, file_path)
    elif language in ("javascript", "typescript"):
        return extract_js_symbols(content, file_path)
    elif language == "csharp":
        return extract_csharp_symbols(content, file_path)
    elif language in ("c", "cpp"):
        return extract_c_symbols(content, file_path, language)
    elif language == "assembly":
        return extract_asm_symbols(content, file_path)
    else:
        return []


# =============================================================================
# Python Symbol Extraction
# =============================================================================


def extract_python_symbols(content: str, file_path: str) -> List[Dict[str, Any]]:
    """Extract symbols from Python code using ast module.

    Args:
        content: Python source code
        file_path: File path for logging

    Returns:
        List of symbol dictionaries
    """
    symbols = []

    try:
        tree = ast.parse(content)
    except SyntaxError as e:
        log.warning(f"Syntax error in {file_path}: {e}")
        return []

    # One pass over the tree. ast.walk visits a class before its body, so a
    # method's id is always recorded before the method itself is reached.
    # (Looking each function up with its own walk was quadratic: a large file
    # took minutes, see ChatMaster-ops issue 139.)
    method_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            method_ids.update(
                id(item)
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
            symbols.append(_extract_python_class(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Methods are listed under their class, not as functions
            if id(node) not in method_ids:
                symbols.append(_extract_python_function(node))

    return symbols


def _extract_python_class(node: ast.ClassDef) -> Dict[str, Any]:
    """Extract class information from AST node."""
    docstring = ast.get_docstring(node)

    # Extract methods
    methods = []
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.append(_extract_python_function(item, parent_class=node.name))

    symbol = {
        "type": "class",
        "name": node.name,
        "qualified_name": node.name,
        "line_start": node.lineno,
        "line_end": node.end_lineno or node.lineno,
        "signature": None,
        "docstring": docstring,
        "methods": methods
    }

    return symbol


def _extract_python_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parent_class: Optional[str] = None
) -> Dict[str, Any]:
    """Extract function/method information from AST node."""
    docstring = ast.get_docstring(node)

    # Build signature
    args = []
    for arg in node.args.args:
        args.append(arg.arg)
    signature = f"def {node.name}({', '.join(args)})"

    if isinstance(node, ast.AsyncFunctionDef):
        signature = "async " + signature

    qualified_name = f"{parent_class}.{node.name}" if parent_class else node.name
    symbol_type = "method" if parent_class else "function"

    return {
        "type": symbol_type,
        "name": node.name,
        "qualified_name": qualified_name,
        "line_start": node.lineno,
        "line_end": node.end_lineno or node.lineno,
        "signature": signature,
        "docstring": docstring
    }


# =============================================================================
# JavaScript/TypeScript Symbol Extraction
# =============================================================================


# Statement keywords that look like `name(...) {`. Words such as `delete` or
# `return` are left out: `delete(x) {` is not a statement, so a match with
# that name is a method.
_JS_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "with"})


def extract_js_symbols(content: str, file_path: str) -> List[Dict[str, Any]]:
    """Extract symbols from JavaScript/TypeScript code using regex.

    Args:
        content: JavaScript/TypeScript source code
        file_path: File path for logging

    Returns:
        List of symbol dictionaries
    """
    symbols = []
    lines = content.split("\n")

    # Extract classes
    class_pattern = re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?class\s+(\w+)(?:\s+extends\s+\w+)?",
        re.MULTILINE
    )
    for match in class_pattern.finditer(content):
        class_name = match.group(1)
        line_num = content[:match.start()].count("\n") + 1
        symbols.append({
            "type": "class",
            "name": class_name,
            "qualified_name": class_name,
            "line_start": line_num,
            "line_end": line_num,  # Approximate
            "signature": None,
            "docstring": _extract_js_comment(lines, line_num - 1)
        })

    # Extract functions
    function_patterns = [
        # function declaration
        re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)", re.MULTILINE),
        # arrow function
        re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*=>", re.MULTILINE),
        # method
        re.compile(r"^\s*(?:async\s+)?(\w+)\s*\(([^)]*)\)\s*{", re.MULTILINE)
    ]

    for pattern in function_patterns:
        for match in pattern.finditer(content):
            func_name = match.group(1)
            if func_name in _JS_CONTROL_KEYWORDS:
                # `if (x) {`, `for (...) {` and the like are not methods.
                continue
            params = match.group(2).strip()
            line_num = content[:match.start()].count("\n") + 1

            symbols.append({
                "type": "function",
                "name": func_name,
                "qualified_name": func_name,
                "line_start": line_num,
                "line_end": line_num,  # Approximate
                "signature": f"{func_name}({params})",
                "docstring": _extract_js_comment(lines, line_num - 1)
            })

    return symbols


def _extract_js_comment(lines: List[str], line_idx: int) -> Optional[str]:
    """Extract JSDoc or comment above a symbol.

    Args:
        lines: Source code lines
        line_idx: Line index (0-based) of the symbol

    Returns:
        Comment text or None
    """
    if line_idx < 1:
        return None

    # Check for JSDoc comment (/** ... */)
    prev_line = lines[line_idx - 1].strip()
    if prev_line.endswith("*/"):
        # Collect multi-line comment
        comment_lines = []
        i = line_idx - 1
        while i >= 0:
            line = lines[i].strip()
            comment_lines.insert(0, line)
            if line.startswith("/**"):
                break
            i -= 1

        if comment_lines:
            # Remove comment markers
            comment = "\n".join(comment_lines)
            comment = re.sub(r"^/\*\*", "", comment)
            comment = re.sub(r"\*/$", "", comment)
            comment = re.sub(r"^\s*\*\s?", "", comment, flags=re.MULTILINE)
            return comment.strip()

    # Check for single-line comment
    if prev_line.startswith("//"):
        return prev_line[2:].strip()

    return None


# =============================================================================
# C# Symbol Extraction
# =============================================================================


def extract_csharp_symbols(content: str, file_path: str) -> List[Dict[str, Any]]:
    """Extract symbols from C# code using regex.

    Args:
        content: C# source code
        file_path: File path for logging

    Returns:
        List of symbol dictionaries
    """
    symbols = []
    lines = content.split("\n")

    # Extract classes
    class_pattern = re.compile(
        r"^\s*(?:public|private|protected|internal)?\s*(?:static|abstract|sealed)?\s*(?:partial\s+)?class\s+(\w+)",
        re.MULTILINE
    )
    for match in class_pattern.finditer(content):
        class_name = match.group(1)
        line_num = content[:match.start()].count("\n") + 1
        symbols.append({
            "type": "class",
            "name": class_name,
            "qualified_name": class_name,
            "line_start": line_num,
            "line_end": line_num,  # Approximate
            "signature": None,
            "docstring": _extract_csharp_comment(lines, line_num - 1)
        })

    # Extract methods
    method_pattern = re.compile(
        r"^\s*(?:public|private|protected|internal)?\s*(?:static|virtual|override|async)?\s*(?:\w+(?:<[\w,\s]+>)?)\s+(\w+)\s*\(([^)]*)\)",
        re.MULTILINE
    )
    for match in method_pattern.finditer(content):
        method_name = match.group(1)
        params = match.group(2).strip()
        line_num = content[:match.start()].count("\n") + 1

        symbols.append({
            "type": "method",
            "name": method_name,
            "qualified_name": method_name,
            "line_start": line_num,
            "line_end": line_num,  # Approximate
            "signature": f"{method_name}({params})",
            "docstring": _extract_csharp_comment(lines, line_num - 1)
        })

    return symbols


def _extract_csharp_comment(lines: List[str], line_idx: int) -> Optional[str]:
    """Extract XML documentation comment above a symbol.

    Args:
        lines: Source code lines
        line_idx: Line index (0-based) of the symbol

    Returns:
        Comment text or None
    """
    if line_idx < 1:
        return None

    # Check for XML doc comment (/// <summary>...)
    comment_lines = []
    i = line_idx - 1
    while i >= 0:
        line = lines[i].strip()
        if not line.startswith("///"):
            break
        comment_lines.insert(0, line[3:].strip())
        i -= 1

    if comment_lines:
        # Extract summary from XML
        comment = "\n".join(comment_lines)
        summary_match = re.search(r"<summary>(.*?)</summary>", comment, re.DOTALL)
        if summary_match:
            return summary_match.group(1).strip()
        return comment

    # Check for single-line comment
    prev_line = lines[line_idx - 1].strip()
    if prev_line.startswith("//"):
        return prev_line[2:].strip()

    return None


# =============================================================================
# C / C++ Symbol Extraction
# =============================================================================

_C_SIGNATURE_MAX = 300
_C_MACRO_VALUE_MAX = 80
_C_KNR_LOOKBACK = 32

# Comments and string/character literals, so braces and semicolons inside
# them cannot be mistaken for code.
_C_NOISE = re.compile(
    r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'",
    re.DOTALL,
)
_C_COMMENT = re.compile(
    r"//[^\n]*|/\*.*?\*/|(\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')",
    re.DOTALL,
)
_C_CONDITIONAL = re.compile(r"^\s*#\s*(if|ifdef|ifndef|elif|else|endif)\b")
_C_PURE_OR_DEFAULTED = re.compile(r"\)[\w\s]*=\s*(?:0|default|delete)\s*$")
_C_LOOKBACK = 256
_C_DEFINE = re.compile(r"^\s*#\s*define\s+([A-Za-z_]\w*)(\([^)]*\))?(.*)$", re.DOTALL)
_C_TYPE_HEADER = re.compile(
    r"\b(struct|union|enum(?:\s+(?:class|struct))?|class)\b\s*([A-Za-z_]\w*)?"
    r"\s*(?:final\s*)?(?::[^{;()]*)?$"
)
_C_IDENT_BEFORE = re.compile(r"([A-Za-z_~][\w:~]*)\s*$")
_C_SIMPLE_DECL = re.compile(r"^[\w\s\*,\[\]]*$")
_C_KNR_HEAD = re.compile(
    r"^[\w\s\*]*?\b([A-Za-z_]\w*)\s*\(([\w\s,]*)\)\s*[\w\s\*,\[\]]+$"
)
_C_FUNC_PTR_TYPEDEF = re.compile(r"\(\s*[\w\s]*[\*\^&]\s*([A-Za-z_]\w*)\s*\)")
_C_LAST_IDENT = re.compile(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*$")
_C_ACCESS = re.compile(r"^(?:(?:public|private|protected)\s*:\s*)+")

# Names that are followed by "(" without being the function being declared.
_C_NOT_A_NAME = frozenset({
    "if", "for", "while", "switch", "return", "sizeof", "do", "else", "case",
    "catch", "defined", "typeof", "alignof", "alignas", "decltype", "noexcept",
    "throw", "static_assert", "_Static_assert", "__attribute__", "__declspec",
    "__pragma", "__asm", "_asm", "asm", "void", "int", "char", "short", "long",
    "float", "double", "unsigned", "signed", "const", "volatile", "struct",
    "union", "enum", "operator", "new", "delete", "requires",
})


def _blank(match: "re.Match[str]") -> str:
    """Replace a match with spaces, keeping its newlines (line numbers hold)."""
    return re.sub(r"[^\n]", " ", match.group(0))


def _collapse(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _c_comment_above(lines: List[str], line_idx: int) -> Optional[str]:
    """The comment directly above a C or C++ symbol, if any."""
    if line_idx < 1 or line_idx > len(lines):
        return None
    prev = lines[line_idx - 1].strip()
    if prev.endswith("*/"):
        collected: List[str] = []
        i = line_idx - 1
        while i >= 0 and len(collected) < 60:
            line = lines[i].strip()
            collected.insert(0, line)
            if "/*" in line:
                break
            i -= 1
        text = "\n".join(collected)
        text = re.sub(r"^.*?/\*+", "", text, count=1, flags=re.DOTALL)
        text = re.sub(r"\*+/\s*$", "", text)
        text = re.sub(r"^\s*\*+\s?", "", text, flags=re.MULTILINE)
        return text.strip() or None
    if prev.startswith("//"):
        collected = []
        i = line_idx - 1
        while i >= 0 and len(collected) < 60 and lines[i].strip().startswith("//"):
            collected.insert(0, lines[i].strip().lstrip("/").strip())
            i -= 1
        return "\n".join(collected).strip() or None
    return None


class _CScanner:
    """One pass over a C or C++ file with comments and literals blanked."""

    def __init__(self, content: str, language: str, is_header: bool) -> None:
        self.lines = content.split("\n")
        self.cpp = language == "cpp"
        self.is_header = is_header
        self.symbols: List[Dict[str, Any]] = []
        text = _C_NOISE.sub(_blank, content)
        # Same line layout, comments blanked, literals kept: macro values
        # such as `#define VERSION "1.2"` are read from this view.
        with_literals = _C_COMMENT.sub(
            lambda m: m.group(0) if m.group(1) else _blank(m), content
        ).split("\n")
        self.text = self._take_preprocessor(text, with_literals)
        self._line_starts = [0]
        for i, ch in enumerate(self.text):
            if ch == "\n":
                self._line_starts.append(i + 1)
        self._pairs = self._match_pairs()

    def _line(self, pos: int) -> int:
        return bisect_right(self._line_starts, pos)

    def _add(self, kind, name, qualified, line_start, line_end, signature) -> None:
        self.symbols.append({
            "type": kind,
            "name": name,
            "qualified_name": qualified,
            "line_start": line_start,
            "line_end": max(line_end, line_start),
            "signature": signature,
            "docstring": _c_comment_above(self.lines, line_start - 1),
        })

    def _take_preprocessor(self, text: str, with_literals: List[str]) -> str:
        """Record #define macros, then blank every preprocessor line.

        Code in an `#else` or `#elif` branch is blanked as well (its macros
        are still recorded): two branches that each open a brace for one
        shared body would otherwise unbalance the scan and hide the rest of
        the file.
        """
        out = text.split("\n")
        if len(with_literals) != len(out):
            with_literals = out
        alternative: List[bool] = []  # per open #if: inside #else/#elif?
        i = 0
        while i < len(out):
            if not out[i].lstrip().startswith("#"):
                if any(alternative):
                    out[i] = " " * len(out[i])
                i += 1
                continue
            conditional = _C_CONDITIONAL.match(out[i])
            if conditional:
                word = conditional.group(1)
                if word in ("if", "ifdef", "ifndef"):
                    alternative.append(False)
                elif word == "endif":
                    if alternative:
                        alternative.pop()
                elif alternative:
                    alternative[-1] = True
            start = i
            parts = [with_literals[i]]
            while out[i].rstrip().endswith("\\") and i + 1 < len(out):
                i += 1
                parts.append(with_literals[i])
            directive = " ".join(part.rstrip().rstrip("\\") for part in parts)
            match = _C_DEFINE.match(directive)
            if match:
                name, params, value = match.group(1), match.group(2), match.group(3)
                value = _collapse(value, _C_MACRO_VALUE_MAX)
                # A bare `#define NAME` is an include guard or a feature flag.
                if params or value:
                    signature = f"{name}{params or ''}"
                    if value:
                        signature = f"{signature} {value}"
                    self._add("macro", name, name, start + 1, i + 1, signature)
            for j in range(start, i + 1):
                out[j] = " " * len(out[j])
            i += 1
        return "\n".join(out)

    def _match_pairs(self) -> Dict[int, int]:
        """Map every opening brace or parenthesis to its closing one."""
        pairs: Dict[int, int] = {}
        braces: List[int] = []
        parens: List[int] = []
        end = len(self.text)
        for i, ch in enumerate(self.text):
            if ch == "{":
                braces.append(i)
            elif ch == "}":
                if braces:
                    pairs[braces.pop()] = i
            elif ch == "(":
                parens.append(i)
            elif ch == ")":
                if parens:
                    pairs[parens.pop()] = i
        for opener in braces + parens:
            pairs[opener] = end
        return pairs

    def _declarator(self, start: int, end: int):
        """Find `name(` in text[start:end]: (name, name_pos, close_paren) or None."""
        i = start
        while i < end:
            if self.text[i] != "(":
                i += 1
                continue
            close = min(self._pairs.get(i, end), end)
            before = _C_IDENT_BEFORE.search(self.text, max(start, i - _C_LOOKBACK), i)
            inner = self.text[i + 1:min(close, i + 1 + _C_LOOKBACK)].lstrip()
            if inner[:1] in ("*", "^", "&") and not before:
                # `void (*handler)(int)`: a function pointer, not a function.
                return None
            if before and before.group(1) not in _C_NOT_A_NAME:
                if inner[:1] in ("*", "^"):
                    return None
                return before.group(1), before.start(1), close
            i = close + 1
        return None

    def _function(self, found, start: int, end_line: int, owner: Optional[str],
                  signature_end: int) -> None:
        name, name_pos, _close = found
        signature = _C_ACCESS.sub("", self.text[start:signature_end].strip())
        short = name.rsplit("::", 1)[-1]
        if owner:
            qualified, kind = f"{owner}::{name}", "method"
        elif "::" in name:
            qualified, kind = name, "method"
        else:
            qualified, kind = name, "function"
        self._add(
            kind, short, qualified, self._line(name_pos), end_line,
            _collapse(signature, _C_SIGNATURE_MAX),
        )

    def scan(self, start: int, end: int, owner: Optional[str] = None) -> None:
        text = self.text
        seg_start = start
        segments: List[tuple] = []  # statements since the last block
        assigned = False
        pending_typedef: Optional[tuple] = None  # (line_start, close_pos)
        i = start
        while i < end:
            ch = text[i]
            if ch == "(":
                i = min(self._pairs.get(i, end), end) + 1
                continue
            if ch == "=":
                assigned = True
            elif ch == ";":
                self._statement(seg_start, i, owner, assigned, pending_typedef)
                segments.append((seg_start, i))
                seg_start = i + 1
                assigned = False
                pending_typedef = None
            elif ch == "{":
                close = min(self._pairs.get(i, end), end)
                keep_segment = False
                if not assigned:
                    keep_segment, pending_typedef = self._block(
                        seg_start, i, close, owner, segments
                    )
                i = close + 1
                if not keep_segment:
                    # A function body or namespace ends the statement; a
                    # struct body or an initializer runs on to its `;`.
                    seg_start = i
                    segments = []
                continue
            i += 1

    def _block(self, seg_start: int, brace: int, close: int,
               owner: Optional[str], segments: List[tuple]):
        """Handle `header {` at this level. Returns (keep_segment, pending_typedef)."""
        text = self.text
        header = text[seg_start:brace]
        stripped = header.strip()
        end_line = self._line(min(close, len(text) - 1)) if text else 1

        if re.fullmatch(r"extern|(?:inline\s+)?namespace(?:\s+[\w:]+)?", stripped):
            self.scan(brace + 1, close, owner)
            return False, None

        if "(" not in header:
            type_match = _C_TYPE_HEADER.search(stripped[-2 * _C_LOOKBACK:])
            if type_match:
                keyword, name = type_match.group(1), type_match.group(2)
                is_typedef = stripped.startswith("typedef")
                line_start = self._line(seg_start + len(header) - len(header.lstrip()))
                if name:
                    qualified = f"{owner}::{name}" if owner else name
                    self._add(
                        "class", name, qualified, line_start, end_line,
                        _collapse(_C_ACCESS.sub("", stripped), _C_SIGNATURE_MAX),
                    )
                    if keyword == "class" or (self.cpp and keyword in ("struct", "union")):
                        self.scan(brace + 1, close, qualified)
                    return True, None
                if is_typedef:
                    return True, (line_start, close)
                return True, None

        found = self._declarator(seg_start, brace)
        if found:
            self._function(found, seg_start, end_line, owner, brace)
            return False, None

        # K&R definition: `int f(a, b) int a; char *b; {`
        if len(header) <= 4 * _C_LOOKBACK and _C_SIMPLE_DECL.match(header):
            for seg in reversed(segments[-_C_KNR_LOOKBACK:]):
                seg_text = text[seg[0]:seg[1]]
                if len(seg_text) > 4 * _C_LOOKBACK:
                    break
                knr = _C_KNR_HEAD.match(seg_text.strip())
                if knr and knr.group(1) not in _C_NOT_A_NAME:
                    name_pos = seg[0] + seg_text.index(knr.group(1) + "(") \
                        if knr.group(1) + "(" in seg_text else seg[0] + seg_text.find(knr.group(1))
                    self._function(
                        (knr.group(1), name_pos, seg[1]), seg[0], end_line, owner, brace
                    )
                    break
                if not _C_SIMPLE_DECL.match(seg_text):
                    break
        return False, None

    def _statement(self, start: int, end: int, owner: Optional[str],
                   assigned: bool, pending_typedef: Optional[tuple]) -> None:
        """Handle a `;`-terminated statement at this level."""
        text = self.text
        stmt = text[start:end]
        stripped = stmt.strip()
        if not stripped:
            return
        if pending_typedef:
            line_start, close = pending_typedef
            match = re.search(r"[A-Za-z_]\w*", text[close + 1:end])
            if match:
                name = match.group(0)
                self._add(
                    "class", name, name, line_start, self._line(end),
                    f"typedef {name}",
                )
            return
        tail = stripped[-_C_LOOKBACK:]
        if assigned and not (owner and _C_PURE_OR_DEFAULTED.search(tail)):
            # An initialized variable. `virtual void f() = 0;` in a class is
            # a method and goes on.
            return
        if stripped.startswith("typedef"):
            match = _C_FUNC_PTR_TYPEDEF.search(stripped[:4 * _C_LOOKBACK]) or _C_LAST_IDENT.search(tail)
            if match and match.group(1) not in _C_NOT_A_NAME:
                name = match.group(1)
                line = self._line(start + len(stmt) - len(stmt.lstrip()))
                self._add(
                    "class", name, name, line, self._line(end),
                    _collapse(stripped, _C_SIGNATURE_MAX),
                )
            return
        if not self.is_header or "(" not in stmt:
            return
        # A prototype in a header (or a method declared in a class body).
        found = self._declarator(start, end)
        if not found:
            return
        name, name_pos, close = found
        if re.fullmatch(r"\s*[\d.][\w.+\-]*\s*", text[name_pos + len(name):close].lstrip(" \t\n(")):
            # `static const int rate(48000);` is a variable, not a prototype.
            return
        has_return_type = bool(
            re.search(
                r"[A-Za-z_]\w*[\s\*&]+$",
                _C_ACCESS.sub("", text[max(start, name_pos - _C_LOOKBACK):name_pos].lstrip()),
            )
        )
        if not has_return_type and not owner:
            # `SOME_MACRO(args);` at file level is not a declaration.
            return
        self._function(found, start + len(stmt) - len(stmt.lstrip()), self._line(name_pos), owner, end)


# Every suffix here is routed to this extractor by
# RepositoryKnowledge._classify_file.
_C_HEADER_SUFFIXES = (".h", ".hh", ".hpp", ".hxx", ".h++", ".inl")


def extract_c_symbols(
    content: str, file_path: str, language: str = "c"
) -> List[Dict[str, Any]]:
    """Extract symbols from C or C++ source, including old DOS-era dialects.

    Finds function definitions (ANSI and K&R, with qualifiers such as
    `far`, `interrupt` or `__cdecl`), structs, unions, enums, typedefs,
    classes with their methods, and `#define` macros that have a value.
    In header files it also records prototypes.

    Args:
        content: Source code
        file_path: File path, used to tell headers from sources
        language: 'c' or 'cpp'

    Returns:
        List of symbol dictionaries, in file order
    """
    try:
        scanner = _CScanner(
            content, language, file_path.lower().endswith(_C_HEADER_SUFFIXES)
        )
        scanner.scan(0, len(scanner.text))
    except RecursionError:
        log.warning(f"Symbol extraction gave up on {file_path}: nesting too deep")
        return []
    return sorted(scanner.symbols, key=lambda s: s["line_start"])


# =============================================================================
# Assembly Symbol Extraction
# =============================================================================

_ASM_NAME = r"[A-Za-z_?$@][\w?$@.]*"
_ASM_PROC = re.compile(rf"^\s*({_ASM_NAME})\s+PROC\b(.*)$", re.IGNORECASE)
_ASM_PROC_NASM = re.compile(rf"^\s*PROC\s+({_ASM_NAME})", re.IGNORECASE)
_ASM_ENDP = re.compile(rf"^\s*(?:({_ASM_NAME})\s+)?ENDP\b", re.IGNORECASE)
_ASM_MACRO = re.compile(
    rf"^\s*(?:({_ASM_NAME})\s+MACRO\b|%i?macro\s+({_ASM_NAME})|\.macro\s+({_ASM_NAME}))(.*)$",
    re.IGNORECASE,
)
_ASM_ENDM = re.compile(r"^\s*(?:ENDM\b|%endmacro\b|\.endm\b)", re.IGNORECASE)
_ASM_EQU = re.compile(
    rf"^\s*(?:({_ASM_NAME})\s+(?:EQU\b|=(?!=))\s*(.+)"
    rf"|%(?:define|assign|xdefine)\s+({_ASM_NAME})\s*(.*)"
    rf"|\.(?:equ|set)\s+({_ASM_NAME})\s*,\s*(.+))$",
    re.IGNORECASE,
)
_ASM_STRUC = re.compile(
    rf"^\s*(?:({_ASM_NAME})\s+STRUCT?\b|STRUC\s+({_ASM_NAME}))", re.IGNORECASE
)
_ASM_LABEL = re.compile(r"^\s*([A-Za-z_?$][\w?$@]*)::?(?!:)")
_ASM_SEGMENT_REGISTERS = frozenset({"cs", "ds", "es", "fs", "gs", "ss"})


def _asm_comment_above(lines: List[str], line_idx: int) -> Optional[str]:
    collected: List[str] = []
    i = line_idx - 1
    while i >= 0 and len(collected) < 40:
        line = lines[i].strip()
        if not line.startswith(";"):
            break
        collected.insert(0, line.lstrip(";").strip())
        i -= 1
    text = "\n".join(line for line in collected if line.strip("-=*#~ ")).strip()
    return text or None


def extract_asm_symbols(content: str, file_path: str) -> List[Dict[str, Any]]:
    """Extract symbols from assembly source (MASM, TASM, NASM and GAS styles).

    Finds `name PROC` blocks, labels outside a PROC that do not start with
    `.` or `@` (so NASM local labels and `@@` are skipped), macros, `EQU` and
    `%define` constants, and `STRUC` blocks.

    Args:
        content: Assembly source
        file_path: File path for logging

    Returns:
        List of symbol dictionaries, in file order
    """
    symbols: List[Dict[str, Any]] = []
    lines = content.split("\n")
    open_proc: Optional[Dict[str, Any]] = None
    macro_depth = 0

    def add(kind: str, name: str, idx: int, signature: Optional[str]) -> Dict[str, Any]:
        symbol = {
            "type": kind,
            "name": name,
            "qualified_name": name,
            "line_start": idx + 1,
            "line_end": idx + 1,
            "signature": signature,
            "docstring": _asm_comment_above(lines, idx),
        }
        symbols.append(symbol)
        return symbol

    for idx, raw in enumerate(lines):
        line = raw.split(";", 1)[0].rstrip()
        if not line.strip():
            continue
        if macro_depth:
            # A macro may define another macro: labels stay hidden until
            # the outer one ends.
            if _ASM_MACRO.match(line):
                macro_depth += 1
            elif _ASM_ENDM.match(line):
                macro_depth -= 1
            continue
        if _ASM_ENDP.match(line):
            if open_proc is not None:
                open_proc["line_end"] = idx + 1
                open_proc = None
            continue
        match = _ASM_PROC.match(line) or _ASM_PROC_NASM.match(line)
        if match:
            open_proc = add("function", match.group(1), idx, _collapse(line, _C_SIGNATURE_MAX))
            continue
        match = _ASM_MACRO.match(line)
        if match:
            name = match.group(1) or match.group(2) or match.group(3)
            add("macro", name, idx, _collapse(line, _C_SIGNATURE_MAX))
            macro_depth = 1
            continue
        match = _ASM_STRUC.match(line)
        if match:
            add("class", match.group(1) or match.group(2), idx, _collapse(line, _C_SIGNATURE_MAX))
            continue
        match = _ASM_EQU.match(line)
        if match:
            name = match.group(1) or match.group(3) or match.group(5)
            add("macro", name, idx, _collapse(line, _C_MACRO_VALUE_MAX + 40))
            continue
        if open_proc is None:
            match = _ASM_LABEL.match(line)
            if match and match.group(1).lower() not in _ASM_SEGMENT_REGISTERS:
                add("function", match.group(1), idx, None)
    return symbols
