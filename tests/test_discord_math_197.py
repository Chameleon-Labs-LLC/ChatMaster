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


def test_a_script_after_a_fraction_applies_to_the_whole_fraction():
    assert convert_latex_math("$\\frac{2}{3}^2$") == "`(2/3)²`"
    assert "(1/2)²" in convert_latex_math("$$\\frac{1}{2}^{2}$$")
    assert convert_latex_math("$\\frac{1}{2}$") == "`1/2`"


def test_escaped_braces_and_root_indices_keep_their_meaning():
    assert convert_latex_math("$\\{x \\in A\\}$") == "`{x ∈ A}`"
    assert convert_latex_math("$\\sqrt[3]{x}$") == "`³√(x)`"
    assert convert_latex_math("$\\sqrt[k]{x}$") == "`root(k, x)`"


def test_two_backtick_code_escaped_dollars_and_templates_are_left_alone():
    for text in ("``$x^2$``", "$x^2\\$ stays", "${PREFIX}/${VERSION}", "costs $ x $ maybe"):
        assert convert_latex_math(text) == text


def test_environments_and_line_breaks():
    out = convert_latex_math("$$\\begin{cases} a & x>0 \\\\ b & x\\le 0\\end{cases}$$")
    assert "begin" not in out and "cases" not in out
    assert "a x>0\nb x≤ 0" in out


def test_converting_twice_changes_nothing_more():
    text = "Area $\\pi r^2$, \\(a_1\\) and $$\\frac{a}{b}$$ with \\$5"
    assert convert_latex_math(convert_latex_math(text)) == convert_latex_math(text)


def test_math_with_a_pipe_is_not_taken_for_a_table():
    assert _format_discord_markdown("The condition is $x=1 | y=2$.") == "The condition is `x=1 | y=2`."
    for text in ("Let \\[x|y\\] hold.", "$$|x|$$", "\\[a + b\\]"):
        out = _format_discord_markdown(text)
        assert out.count("```") == 2, out
        inside = out.split("```")[1]
        assert "|" in inside or "a + b" in inside
    table = _format_discord_markdown("| a | b |\n|---|---|\n| 1 | 2 |")
    assert table.count("```") == 2 and "| 1 | 2 |" in table


def test_a_table_whose_cells_are_code_spans_is_still_a_table():
    out = _format_discord_markdown("`Name` | `Value`\n--- | ---\n`x` | `1`")
    assert out.count("```") == 2
    inside = out.split("```")[1]
    assert "`Name` | `Value`" in inside and "`x` | `1`" in inside

def test_left_alone_urls_shell_and_plain_words():
    from app.discord_math import convert_latex_math
    for text in ("[link](https://e.com/$x$)", "see https://e.com/q?a=$x$&b=1 now",
                 "HTTPS://E.COM/$x$", "<https://e.com/$y$>", "cd $DIR_A/x$",
                 "echo $$ and $$ again", "\\[ some words \\]", "$\\,$"):
        assert convert_latex_math(text) == text, text
    assert convert_latex_math("[the $x$ link](https://e.com/p)") == "[the `x` link](https://e.com/p)"


def test_unclosed_delimiters_stay_fast():
    import time
    from app.discord_math import convert_latex_math
    for text in ("\\(" * 20000, "\\[" * 20000, "$$" + "x" * 20000):
        start = time.monotonic()
        convert_latex_math(text)
        assert time.monotonic() - start < 1.0


def test_council_round_two_cases():
    import time
    from app.discord_math import convert_latex_math as c
    assert c(r"$\frac{1}{2}\frac{3}{4}$") == "`(1/2)(3/4)`"
    assert c(r"$2\frac{1}{2}$") == "`2(1/2)`"
    assert c(r"$2 \frac{1}{2}$") == "`2 (1/2)`"
    assert c(r"$\frac{1}{2} \frac{3}{4}$") == "`(1/2) (3/4)`"
    for text in (r"\[1\]", r"see \[-\] here", "$$5 - $$10", "echo $$ + $$", "$x${y}"):
        assert c(text) == text, text
    assert "```" in c(r"\[a + b\]")
    start = time.monotonic()
    c("](" * 20000 + "$x$")
    assert time.monotonic() - start < 1.0


def test_escaped_delimiters_and_plain_display_math():
    from app.discord_math import convert_latex_math as c
    for text in (r"\\(x^2\\)", r"\\[x^2\\]"):
        assert c(text) == text, text
    assert c(r"\(x^2\)") == "`x²`"
    assert "```\n|x|\n```" in c("$$|x|$$")
    assert "```\na + b\n```" in c("$$a + b$$")
    for text in ("$$5 - $$10", "echo $$ + $$", "echo /tmp/$$/job-$$.log"):
        assert c(text) == text, text
