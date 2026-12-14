"""Symbol extraction utilities for repository indexing.

Extracts functions, classes, methods, and docstrings from code files
in various programming languages.

Supported languages:
- Python (using ast module)
- JavaScript/TypeScript (using regex patterns)
- C# (using regex patterns)
"""
from __future__ import annotations

import ast
import logging
import re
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
        - type: 'function', 'class', 'method'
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
