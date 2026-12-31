"""LaTeX math in model replies, made readable in Discord (ops #197).

Discord does not render TeX: ``$x_1^2$`` shows as raw markup, and its own
markdown reads ``_`` and ``*`` inside it as italics. Replies are told to
write math as plain text (``MATH_FORMAT_GUIDANCE``), and
``convert_latex_math`` turns what still arrives into Unicode text inside
code spans, where Discord markdown leaves it alone.
"""
from __future__ import annotations

import re

MATH_FORMAT_GUIDANCE = (
    "Formatting math: Discord does not render LaTeX. Never use $...$, $$...$$, "
    "\\(...\\) or \\[...\\]. Write math as plain text with Unicode symbols, such "
    "as x² + y² = r², a/b, √2, π ≈ 3.14, and put longer equations in a code "
    "block."
)

_SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠",
    "approx": "≈", "equiv": "≡", "sim": "∼", "propto": "∝", "infty": "∞",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒",
    "Leftarrow": "⇐", "leftrightarrow": "↔", "Leftrightarrow": "⇔", "implies": "⇒",
    "iff": "⇔", "mapsto": "↦", "sum": "Σ", "prod": "Π", "int": "∫",
    "oint": "∮", "partial": "∂", "nabla": "∇", "in": "∈", "notin": "∉",
    "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "cup": "∪", "cap": "∩",
    "emptyset": "∅", "forall": "∀", "exists": "∃", "neg": "¬", "land": "∧",
    "lor": "∨", "circ": "∘", "degree": "°", "ldots": "…", "dots": "…",
    "cdots": "⋯", "angle": "∠", "perp": "⊥", "parallel": "∥", "hbar": "ħ",
    "ell": "ℓ", "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε",
    "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ", "vartheta": "ϑ",
    "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "upsilon": "υ", "phi": "φ",
    "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "quad": " ", "qquad": "  ", "lim": "lim", "log": "log", "ln": "ln",
    "sin": "sin", "cos": "cos", "tan": "tan", "exp": "exp", "max": "max",
    "min": "min", "det": "det",
}
_SUPERSCRIPT = str.maketrans("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ")
_SUBSCRIPT = str.maketrans("0123456789+-=()aeoxijnmk", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓᵢⱼₙₘₖ")
_SUP_CHARS = set("0123456789+-=()ni")
_SUB_CHARS = set("0123456789+-=()aeoxijnmk")

# Code is left as it is: fenced blocks and inline spans of one or two
# backticks.
# Also left alone: URLs and Markdown link targets, where "$" is part of the
# address. A link target stops at a bracket, so each "](" scans only
# up to the next one and many unclosed ones stay linear.
_CODE_RE = re.compile(
    r"```.*?```|``[^\n]*?``|`[^`\n]*`|<?(?i:https?)://[^\s<>]+|\]\([^()\[\]\s]{0,2000}\)", re.S)
# Math bodies have a length cap, so an unclosed delimiter costs a bounded
# scan, not one to the end of the reply for every opening mark.
# An escaped delimiter (\\( or \\[, a literal backslash then a bracket) is
# left as written.
_DISPLAY_RE = re.compile(r"\$\$(.{1,1000}?)\$\$|(?<!\\)\\\[(.{1,1000}?)(?<!\\)\\\]", re.S)
_PAREN_RE = re.compile(r"(?<!\\)\\\((.{1,500}?)(?<!\\)\\\)", re.S)
# Inline $...$: no space just inside either "$", no "$" or newline within,
# neither "$" escaped, and not next to a word character or digit, so
# "$5 and $10" is not math. "${" is template syntax, not math. "$ x $",
# with spaces inside, is left raw (Pandoc's rule).
_INLINE_RE = re.compile(r"(?<![\\$\w])\$(?=[^\s{])([^$\n]+?)(?<=\S)(?<!\\)\$(?![\w${])")
# What makes an inline $...$ math and not a price: TeX markup, or a single
# letter such as $x$.
_TEX_SIGNAL_RE = re.compile(r"[\\^_{}=]|^[A-Za-z]$")


def _script(body: str, table, allowed: set, mark: str) -> str:
    if body and all(c in allowed for c in body):
        return body.translate(table)
    return f"{mark}({body})" if len(body) > 1 else f"{mark}{body}"


def tex_to_text(tex: str) -> str:
    """TeX math as Unicode plain text. Unknown commands keep their name."""
    s = tex.strip()
    # Escaped braces are literal (set notation); they come back at the end.
    s = re.sub(r"\\\{|\\lbrace\b", _LBRACE, s)
    s = re.sub(r"\\\}|\\rbrace\b", _RBRACE, s)
    s = re.sub(r"\\(begin|end)\s*\{[^{}]*\}", "", s)
    s = re.sub(r"\\\\", "\n", s)
    s = re.sub(r"\\(left|right|big|Big|bigg|Bigg)\b\s*", "", s)
    s = re.sub(r"\\(text|mathrm|mathbf|mathit|mathsf|mathtt|operatorname|textbf|textit)\s*\{([^{}]*)\}",
               r"\2", s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    # Innermost first, so nested fractions and roots come out right.
    for _ in range(10):
        before = s
        s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", _fraction, s)
        s = re.sub(r"\\sqrt\s*\[([^\]]*)\]\s*\{([^{}]*)\}", _root, s)
        s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: f"√{_group(m.group(1))}", s)
        s = re.sub(r"\^\s*\{([^{}]*)\}", lambda m: _script(m.group(1), _SUPERSCRIPT, _SUP_CHARS, "^"), s)
        s = re.sub(r"_\s*\{([^{}]*)\}", lambda m: _script(m.group(1), _SUBSCRIPT, _SUB_CHARS, "_"), s)
        if s == before:
            break
    s = re.sub(r"\\([A-Za-z]+)", lambda m: _SYMBOLS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\^([A-Za-z0-9+\-])", lambda m: _script(m.group(1), _SUPERSCRIPT, _SUP_CHARS, "^"), s)
    s = re.sub(r"_([A-Za-z0-9])", lambda m: _script(m.group(1), _SUBSCRIPT, _SUB_CHARS, "_"), s)
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    s = s.replace("&", " ").replace(_LBRACE, "{").replace(_RBRACE, "}")
    s = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in s.split("\n"))
    return s.strip()


_LBRACE, _RBRACE = "\x01", "\x02"


def _fraction(m: re.Match) -> str:
    frac = f"{_group(m.group(1))}/{_group(m.group(2))}"
    # A script after it applies to the whole fraction: (1/2)², not 1/2².
    # So does a number, letter or another fraction right next to it:
    # (1/2)(3/4) and 2(1/2), not 1/23/4 and 21/2. TeX ignores the spaces
    # between them, so "2 \frac{1}{2}" is 2 (1/2), not the mixed number 2 1/2.
    after = m.string[m.end():].lstrip()
    before = m.string[:m.start()].rstrip()
    if (after[:1] in ("^", "_") or re.match(r"[\\\w(]", after)
            or re.search(r"[\w)}]$", before)):
        return f"({frac})"
    return frac


def _root(m: re.Match) -> str:
    index, body = m.group(1).strip(), m.group(2)
    if index and all(c in _SUP_CHARS for c in index):
        return f"{index.translate(_SUPERSCRIPT)}√({body})"
    return f"root({index}, {body})"


def _group(part: str) -> str:
    """A fraction or root operand, in parentheses unless it is one token."""
    part = part.strip()
    return part if re.fullmatch(r"\d+(?:\.\d+)?|[A-Za-z]|\\[A-Za-z]+|[^\x00-\x7f]", part) else f"({part})"


def _looks_like_bracket_math(body: str) -> bool:
    """\\[...\\] and \\(...\\) need TeX markup, or an operator with a letter
    or digit (a + b). Not plain words, and not a Markdown-escaped bracket
    such as \\[1\\] or \\[-\\]."""
    if _looks_like_math(body):
        return True
    return (not body.rstrip().endswith("/") and bool(re.search(r"[+\-*/<>|]", body))
            and bool(re.search(r"[A-Za-z0-9]", body)))


def _looks_like_display_math(match_body: tuple) -> bool:
    """$$...$$ needs TeX markup, or an operator next to a letter or digit
    with no space just inside the delimiters ($$|x|$$, $$a + b$$). A shell's
    "$$ + $$" (its process id) and "$$5 - $$10" are not math."""
    dollar, bracket = match_body
    if bracket is not None:
        return _looks_like_bracket_math(bracket)
    if _looks_like_math(dollar):
        return True
    # Begins and ends with a letter, digit, bar or bracket: not a shell
    # path between two "$$" such as /tmp/$$/job-$$.log.
    return (bool(re.match(r"[A-Za-z0-9|(\[-]", dollar)) and bool(re.search(r"[A-Za-z0-9|)\]]$", dollar))
            and _looks_like_bracket_math(dollar))


def _looks_like_math(body: str) -> bool:
    """TeX markup, or a single letter such as $x$. Not a shell path such as
    $DIR_A/x/ or $HOME/bin, and not plain words in \\[...\\] or between a
    shell's "$$" (its process id)."""
    if body.rstrip().endswith("/") or re.match(r"[A-Z][A-Z0-9_]*/", body):
        return False
    return bool(_TEX_SIGNAL_RE.search(body))


def _inline(m: "re.Match", tex: str) -> str:
    out = tex_to_text(tex).replace("`", chr(39))
    return f"`{out}`" if out else m.group(0)


def _display(m: "re.Match", tex: str) -> str:
    out = tex_to_text(tex).replace("```", chr(39) * 3)
    return f"\n```\n{out}\n```\n" if out else m.group(0)


def _if_math(convert, group_text, test=None):
    test = test or _looks_like_math

    def sub(m):
        tex = group_text(m)
        return convert(m, tex) if test(tex) else m.group(0)
    return sub


def _display_sub(m):
    groups = (m.group(1), m.group(2))
    tex = groups[0] if groups[0] is not None else groups[1]
    return _display(m, tex) if _looks_like_display_math(groups) else m.group(0)


_STEPS = (
    lambda t: _DISPLAY_RE.sub(_display_sub, t),
    lambda t: _PAREN_RE.sub(_if_math(_inline, lambda m: m.group(1), _looks_like_bracket_math), t),
    lambda t: _INLINE_RE.sub(_if_math(_inline, lambda m: m.group(1)), t),
)


def _outside_code(text: str, step) -> str:
    out, last = [], 0
    for code in _CODE_RE.finditer(text):
        out.append(step(text[last:code.start()]))
        out.append(code.group(0))
        last = code.end()
    out.append(step(text[last:]))
    return "".join(out)


def convert_latex_math(text: str) -> str:
    """``text`` with LaTeX math outside code turned into readable text in
    code spans (inline) or code blocks (display)."""
    if not text or not any(mark in text for mark in ("$", "\\(", "\\[")):
        return text
    # Each step skips code, including the code a step before it made.
    for step in _STEPS:
        text = _outside_code(text, step)
    return text
