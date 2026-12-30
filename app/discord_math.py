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

# Code is left as it is: fenced blocks and inline spans.
_CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_DISPLAY_RE = re.compile(r"\$\$(.+?)\$\$|\\\[(.+?)\\\]", re.S)
_PAREN_RE = re.compile(r"\\\((.+?)\\\)", re.S)
# Inline $...$: no space just inside either "$", no "$" or newline within,
# and not next to a word character or digit, so "$5 and $10" is not math.
_INLINE_RE = re.compile(r"(?<![\\$\w])\$(?=\S)([^$\n]+?)(?<=\S)\$(?![\w$])")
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
    s = re.sub(r"\\(left|right|big|Big|bigg|Bigg)\b\s*", "", s)
    s = re.sub(r"\\(text|mathrm|mathbf|mathit|mathsf|mathtt|operatorname|textbf|textit)\s*\{([^{}]*)\}",
               r"\2", s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    # Innermost first, so nested fractions and roots come out right.
    for _ in range(10):
        before = s
        s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
                   lambda m: f"{_group(m.group(1))}/{_group(m.group(2))}", s)
        s = re.sub(r"\\sqrt\s*\[([^\]]*)\]\s*\{([^{}]*)\}",
                   lambda m: f"{m.group(1).translate(_SUPERSCRIPT)}√({m.group(2)})", s)
        s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: f"√{_group(m.group(1))}", s)
        s = re.sub(r"\^\s*\{([^{}]*)\}", lambda m: _script(m.group(1), _SUPERSCRIPT, _SUP_CHARS, "^"), s)
        s = re.sub(r"_\s*\{([^{}]*)\}", lambda m: _script(m.group(1), _SUBSCRIPT, _SUB_CHARS, "_"), s)
        if s == before:
            break
    s = re.sub(r"\\([A-Za-z]+)", lambda m: _SYMBOLS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\^([A-Za-z0-9+\-])", lambda m: _script(m.group(1), _SUPERSCRIPT, _SUP_CHARS, "^"), s)
    s = re.sub(r"_([A-Za-z0-9])", lambda m: _script(m.group(1), _SUBSCRIPT, _SUB_CHARS, "_"), s)
    s = s.replace("{", "").replace("}", "").replace("\\\\", "\n").replace("\\", "")
    s = s.replace("&", " ")
    return re.sub(r"[ \t]+", " ", s).strip()


def _group(part: str) -> str:
    """A fraction or root operand, in parentheses unless it is one token."""
    part = part.strip()
    return part if re.fullmatch(r"\d+(?:\.\d+)?|[A-Za-z]|\\[A-Za-z]+|[^\x00-\x7f]", part) else f"({part})"


def _inline(tex: str) -> str:
    return f"`{tex_to_text(tex).replace('`', chr(39))}`"


def _display(tex: str) -> str:
    return f"\n```\n{tex_to_text(tex).replace('```', chr(39) * 3)}\n```\n"


def _convert_prose(text: str) -> str:
    text = _DISPLAY_RE.sub(lambda m: _display(m.group(1) or m.group(2)), text)
    text = _PAREN_RE.sub(lambda m: _inline(m.group(1)), text)
    return _INLINE_RE.sub(
        lambda m: _inline(m.group(1)) if _TEX_SIGNAL_RE.search(m.group(1)) else m.group(0),
        text,
    )


def convert_latex_math(text: str) -> str:
    """``text`` with LaTeX math outside code turned into readable text in
    code spans (inline) or code blocks (display)."""
    if not text or not any(mark in text for mark in ("$", "\\(", "\\[")):
        return text
    out, last = [], 0
    for code in _CODE_RE.finditer(text):
        out.append(_convert_prose(text[last:code.start()]))
        out.append(code.group(0))
        last = code.end()
    out.append(_convert_prose(text[last:]))
    return "".join(out)
