"""Tests for the shared interactive docs renderer (tri-state collapse)."""
from app.interactive_docs import (
    DocCategory, DocItem, escape_html, markdown_to_html, render_interactive_page,
)

HOSTILE = "<img src=x onerror=alert(1)>"


def _page(**kwargs):
    cats = [
        DocCategory(name="General", items=[
            DocItem(id="alpha", title="/alpha", brief="First command",
                    details_html="<div class='item-long'>Long A</div>"),
            DocItem(id="beta", title="/beta", brief="Second command"),
        ]),
        DocCategory(name="Games", items=[
            DocItem(id="dice", title="/dice", brief="Roll dice"),
        ]),
        DocCategory(name="Empty", items=[]),
    ]
    defaults = dict(title="Test Page", categories=cats)
    defaults.update(kwargs)
    return render_interactive_page(**defaults)


def test_escape_html():
    assert escape_html(HOSTILE) == "&lt;img src=x onerror=alert(1)&gt;"
    assert escape_html('a"b\'c&d') == "a&quot;b&#39;c&amp;d"


def test_tristate_control_present():
    html = _page()
    for btn_id in ("state-btn-1", "state-btn-2", "state-btn-3"):
        assert btn_id in html
    assert "setViewState(1)" in html and "setViewState(3)" in html
    assert "▶ Categories" in html
    assert "▼ Commands" in html
    assert "▼▼ Full Details" in html
    # Old two-state controls must be gone
    assert "expandAll()" not in html
    assert "collapseAll()" not in html


def test_custom_labels():
    html = _page(labels=("Categories", "Channels", "Full Topics"))
    assert "▼ Channels" in html
    assert "▼▼ Full Topics" in html


def test_categories_are_collapsible_sections():
    html = _page()
    assert "<section class='category'" in html
    assert "toggleCategory(this.parentElement)" in html
    assert "id='cat-general'" in html


def test_items_render_collapsed_by_default_and_state_two_is_initial():
    html = _page()
    assert "class='item collapsed'" in html
    assert "id='item-alpha'" in html
    assert "setViewState(2);" in html  # initial state = items visible, details collapsed


def test_details_html_rendered_raw_but_title_and_brief_escaped():
    cats = [DocCategory(name="X", items=[
        DocItem(id="h", title=HOSTILE, brief=HOSTILE, details_html="<b>bold-ok</b>")])]
    html = render_interactive_page(title="T", categories=cats)
    assert "<b>bold-ok</b>" in html
    assert HOSTILE not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_empty_category_skipped():
    html = _page()
    assert "Empty" not in html


def test_search_and_nav_present():
    html = _page()
    assert "searchItems(this.value)" in html
    assert "buildNavTree()" in html


def test_markdown_to_html_conversion():
    out = markdown_to_html("Intro line.\n\n**Usage:**\n• `/be` - List all\n• Second item\n1. Step one")
    assert "<p>Intro line.</p>" in out
    assert "<strong>Usage:</strong>" in out
    assert "<code>/be</code>" in out
    assert '<ul class="help-list">' in out
    assert "<li>Second item</li>" in out
    assert '<ol class="help-list">' in out
    assert "<li>Step one</li>" in out
    # HTML is escaped before markdown conversion
    assert markdown_to_html(HOSTILE) == f"<p>{escape_html(HOSTILE)}</p>"


def test_brief_renders_markdown():
    cats = [DocCategory(name="G", items=[
        DocItem(id="a", title="/a", brief="Use **bold** and `code` here.")])]
    html = render_interactive_page(title="T", categories=cats)
    assert "<strong>bold</strong>" in html
    assert "<code>code</code>" in html
    assert "**bold**" not in html


def test_access_note_renders_markdown():
    html = _page(access_note="**Access Required:** use `/help` first.")
    assert "<strong>Access Required:</strong>" in html
    assert "**Access Required:**" not in html


def test_hostile_category_name_cannot_escape_section_id():
    payload = "x'><img/src=x/onerror=alert(document.domain)>"
    cats = [DocCategory(name=payload, items=[
        DocItem(id="a", title="/a", brief="b")])]
    html = render_interactive_page(title="T", categories=cats)
    assert "<img/src=x" not in html                    # payload never raw
    assert "id='cat-ximgsrcxonerroralertdocumentdomain'" in html
    assert escape_html(payload) in html                # still displayed, escaped


def test_duplicate_and_empty_slugs_get_unique_ids():
    cats = [
        DocCategory(name="Dev Ops", items=[DocItem(id="a", title="/a", brief="b")]),
        DocCategory(name="dev-ops", items=[DocItem(id="b", title="/b", brief="b")]),
        DocCategory(name="<>", items=[DocItem(id="c", title="/c", brief="b")]),
    ]
    html = render_interactive_page(title="T", categories=cats)
    assert "id='cat-dev-ops'" in html
    assert "id='cat-dev-ops-2'" in html
    assert "id='cat-category'" in html                 # empty slug fallback


def test_nav_tree_never_uses_innerhtml_for_category():
    html = _page()
    assert "catTitle.innerHTML" not in html
    assert "document.createTextNode(cat)" in html


def test_search_uncollapses_category_before_measuring_item():
    html = _page()
    body = html[html.index("function searchItems"):]
    expand = body.index("sec.classList.remove('collapsed')")
    measure = body.index("updateItemContentHeight(el)")
    assert expand < measure


def test_help_generator_uses_shared_renderer(tmp_path):
    from app.help_generator import HelpGenerator
    entries = {
        "help": {"name": "help", "description": "Show help", "long": "Long help text.",
                 "usages": ["/help"], "category": "General",
                 "requires_manage_channels": False, "requires_manage_roles": False,
                 "requires_administrator": False},
        "wall": {"name": "wall", "description": "Post to the wall", "long": "",
                 "usages": [], "category": "BBS",
                 "requires_manage_channels": True, "requires_manage_roles": False,
                 "requires_administrator": False},
    }
    gen = HelpGenerator(entries, admin_only_names=set(), output_dir=str(tmp_path))
    gen.generate_html_interactive(list(entries.values()), "Test Help", "test-help.html")
    html = (tmp_path / "test-help.html").read_text(encoding="utf-8")
    assert "state-btn-2" in html                      # tri-state control
    assert "<section class='category'" in html        # collapsible categories
    assert "id='item-help'" in html
    assert "/help" in html
    assert "Long help text." in html
    assert "🔧 Manage Channels" in html               # badge preserved
    assert "/help" in html and "Examples:" in html    # usage block preserved
    assert "expandAll()" not in html


def test_nav_click_clears_state_button_highlight():
    html = _page()
    nav_onclick = html[html.index("navItem.onclick"):html.index("itemsDiv.appendChild(navItem)")]
    assert "clearActiveStateButton();" in nav_onclick
