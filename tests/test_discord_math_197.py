"""Ops #197: LaTeX math in replies is turned into readable text."""
from app.discord_client import _format_discord_markdown
from app.discord_math import MATH_FORMAT_GUIDANCE, convert_latex_math, tex_to_text


def test_inline_math_becomes_text_in_a_code_span():
    assert convert_latex_math("The area is $A = \\pi r^2$ here.") == "The area is `A = π r²` here."
    assert convert_latex_math("Use \\(x_1 + x_2\\) here") == "Use `x₁ + x₂` here"
    assert convert_latex_math("let $x$ be") == "let `x` be"
    assert convert_latex_math("$\\alpha \\leq \\beta$, and $a_{ij}$") == "`α ≤ β`, and `aᵢⱼ`"


def test_display_math_becomes_a_code_block():
    out = convert_latex_math("Roots: $$\\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}$$ done")
    assert "```\n(-b ± √(b²-4ac))/(2a)\n```" in out
    assert "```\nE = mc²\n```" in convert_latex_math("\\[E = mc^2\\]")


def test_prices_and_code_are_left_alone():
    for text in ("It costs $5 and $10 total.", "code `$x^2$` stays",
                 "```\n$$a^2$$\n```", "Pay $5=$10?", "escaped \\$x^2\\$ stays"):
        assert convert_latex_math(text) == text


def test_markdown_characters_inside_math_are_kept_out_of_discord_markdown():
    out = _format_discord_markdown("We get $a_1 * a_2$ and $b_1$.")
    assert out == "We get `a₁ * a₂` and `b₁`."


def test_tex_to_text_details():
    assert tex_to_text("\\sum_{i=1}^{n} i") == "Σᵢ₌₁ⁿ i"
    assert tex_to_text("\\frac{1}{2}") == "1/2"
    assert tex_to_text("\\sqrt[3]{x}") == "³√(x)"
    assert tex_to_text("x^{ab}") == "x^(ab)"
    assert tex_to_text("\\text{speed} = \\frac{d}{t}") == "speed = d/t"
    assert tex_to_text("\\left( a \\right)") == "( a )"


def test_the_reply_guidance_names_the_markup_to_avoid():
    assert "LaTeX" in MATH_FORMAT_GUIDANCE and "$$" in MATH_FORMAT_GUIDANCE
