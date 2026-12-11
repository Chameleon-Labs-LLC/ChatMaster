"""Generic interactive HTML documentation renderer.

Shared page shell (theme toggle, sidebar nav, search, tri-state
expand/collapse) for the docs.chameleonlabs.ai pages: command help pages
(help_generator.py) and per-guild channel guides (channel_guide.py).

Extracted from help_generator._generate_interactive_html_template.
"""
import json
import re
from dataclasses import dataclass, field


@dataclass
class DocItem:
    id: str                # DOM id suffix; rendered as id='item-<id>'
    title: str             # display title, e.g. "/help" or "#general" (escaped by renderer)
    brief: str             # one-line always-visible description (escaped by renderer)
    details_html: str = ""  # pre-built, ALREADY-ESCAPED HTML for expanded details


@dataclass
class DocCategory:
    name: str
    items: list = field(default_factory=list)


def escape_html(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def _slug(name: str) -> str:
    """Reduce a category name to a safe DOM-id slug ([a-z0-9-] only).

    Category names can be attacker-controlled (Discord category names feed the
    channel guide), so anything outside the whitelist is stripped rather than
    interpolated into the id attribute.
    """
    return re.sub(r"[^a-z0-9-]", "", name.lower().replace(" ", "-"))


def markdown_to_html(text: str) -> str:
    """Escape HTML then convert lightweight markdown to HTML.

    Handles **bold**, `code`, bullet (• ) and numbered (1. ) lists, and
    wraps plain lines in <p> (blank lines become <br>). Used for command
    long-help text, item briefs, and access notes so the generated pages
    render markdown instead of showing it raw.
    """
    if not text:
        return ""

    text = escape_html(text)

    # Convert markdown bold **text** to <strong>text</strong>
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)

    # Convert backticks `text` to <code>text</code>
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)

    # Convert bullet lists (• ) and numbered lists (1. ) into proper HTML
    lines = text.split("\n")
    result_lines = []
    in_ul = False
    in_ol = False
    num_pattern = re.compile(r"^(\d+)\.\s+(.+)$")

    for line in lines:
        stripped = line.strip()

        if stripped.startswith("• "):
            if in_ol:
                result_lines.append("</ol>")
                in_ol = False
            if not in_ul:
                result_lines.append('<ul class="help-list">')
                in_ul = True
            result_lines.append(f"<li>{stripped[2:]}</li>")
            continue

        num_match = num_pattern.match(stripped)
        if num_match:
            if in_ul:
                result_lines.append("</ul>")
                in_ul = False
            if not in_ol:
                result_lines.append('<ol class="help-list">')
                in_ol = True
            result_lines.append(f"<li>{num_match.group(2)}</li>")
            continue

        if in_ul:
            result_lines.append("</ul>")
            in_ul = False
        if in_ol:
            result_lines.append("</ol>")
            in_ol = False

        if stripped:
            result_lines.append(f"<p>{stripped}</p>")
        else:
            result_lines.append("<br>")

    if in_ul:
        result_lines.append("</ul>")
    if in_ol:
        result_lines.append("</ol>")

    return "\n".join(result_lines)


def render_interactive_page(*, title, categories, labels=("Categories", "Commands", "Full Details"),
                            header_note="", access_note="", search_placeholder="Search...") -> str:
    """Render a full interactive HTML page with a tri-state view control.

    States: 1 = category headers only, 2 = items visible with details
    collapsed (initial), 3 = everything expanded.
    """
    categories = [c for c in categories if c.items]
    nav_json = [{"id": it.id, "title": it.title, "category": c.name}
                for c in categories for it in c.items]

    html_parts = [
        "<!DOCTYPE html>",
        "<html lang='en'>",
        "<head>",
        "  <meta charset='UTF-8'>",
        "  <meta name='viewport' content='width=device-width, initial-scale=1.0'>",
        f"  <title>{escape_html(title)}</title>",
        "  <style>",
        "    :root {",
        "      --bg-primary: #0b0b0b;",
        "      --bg-secondary: #1a1a2e;",
        "      --bg-tertiary: rgba(15, 15, 30, 0.85);",
        "      --bg-command: rgba(0, 255, 255, 0.12);",
        "      --bg-hover: rgba(0, 255, 255, 0.15);",
        "      --text-primary: #c7f0f7;",
        "      --text-secondary: #a0d0d7;",
        "      --accent-primary: #00ffff;",
        "      --accent-secondary: #ff00ff;",
        "      --border-color: rgba(0, 255, 255, 0.25);",
        "      --shadow-color: rgba(0, 255, 255, 0.15);",
        "      --code-bg: rgba(0, 255, 255, 0.08);",
        "      --code-text: #00ff88;",
        "    }",
        "    [data-theme='light'] {",
        "      --bg-primary: #f5f7fa;",
        "      --bg-secondary: #c3cfe2;",
        "      --bg-tertiary: white;",
        "      --bg-command: #f7fafc;",
        "      --bg-hover: rgba(66, 153, 225, 0.1);",
        "      --text-primary: #2d3748;",
        "      --text-secondary: #4a5568;",
        "      --accent-primary: #2b6cb0;",
        "      --accent-secondary: #805ad5;",
        "      --border-color: #e2e8f0;",
        "      --shadow-color: rgba(0, 0, 0, 0.1);",
        "      --code-bg: #edf2f7;",
        "      --code-text: #276749;",
        "    }",
        "    * { margin: 0; padding: 0; box-sizing: border-box; }",
        "    body {",
        "      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;",
        "      background: linear-gradient(135deg, var(--bg-primary) 0%, var(--bg-secondary) 100%);",
        "      color: var(--text-primary);",
        "      line-height: 1.6;",
        "      min-height: 100vh;",
        "      transition: background 0.3s ease, color 0.3s ease;",
        "    }",
        "    .layout {",
        "      display: flex;",
        "      min-height: 100vh;",
        "    }",
        "    .sidebar {",
        "      width: 280px;",
        "      background: var(--bg-tertiary);",
        "      border-right: 1px solid var(--border-color);",
        "      overflow-y: auto;",
        "      position: sticky;",
        "      top: 0;",
        "      height: 100vh;",
        "      padding: 20px;",
        "    }",
        "    .sidebar-header {",
        "      margin-bottom: 20px;",
        "    }",
        "    .theme-toggle {",
        "      background: var(--accent-primary);",
        "      color: var(--bg-primary);",
        "      border: none;",
        "      padding: 8px 16px;",
        "      border-radius: 6px;",
        "      cursor: pointer;",
        "      font-size: 0.9em;",
        "      width: 100%;",
        "      margin-bottom: 15px;",
        "      transition: opacity 0.2s;",
        "    }",
        "    .theme-toggle:hover {",
        "      opacity: 0.8;",
        "    }",
        "    .search-box {",
        "      width: 100%;",
        "      padding: 10px;",
        "      border: 1px solid var(--border-color);",
        "      border-radius: 6px;",
        "      background: var(--bg-command);",
        "      color: var(--text-primary);",
        "      font-size: 0.9em;",
        "      margin-bottom: 20px;",
        "    }",
        "    .search-box:focus {",
        "      outline: 2px solid var(--accent-primary);",
        "      outline-offset: 2px;",
        "    }",
        "    .nav-category {",
        "      margin-bottom: 20px;",
        "    }",
        "    .nav-category-title {",
        "      color: var(--accent-secondary);",
        "      font-weight: 600;",
        "      margin-bottom: 8px;",
        "      font-size: 0.95em;",
        "      cursor: pointer;",
        "      user-select: none;",
        "      display: flex;",
        "      align-items: center;",
        "      gap: 6px;",
        "    }",
        "    .nav-category-title:hover {",
        "      color: var(--accent-primary);",
        "    }",
        "    .nav-category-icon {",
        "      font-size: 0.7em;",
        "      transition: transform 0.2s;",
        "    }",
        "    .nav-category.collapsed .nav-category-icon {",
        "      transform: rotate(-90deg);",
        "    }",
        "    .nav-items {",
        "      padding-left: 12px;",
        "      transition: max-height 0.3s ease;",
        "      overflow: hidden;",
        "    }",
        "    .nav-category.collapsed .nav-items {",
        "      max-height: 0 !important;",
        "    }",
        "    .nav-item {",
        "      padding: 6px 8px;",
        "      margin: 2px 0;",
        "      border-radius: 4px;",
        "      font-size: 0.85em;",
        "      cursor: pointer;",
        "      color: var(--text-secondary);",
        "      transition: background 0.2s, color 0.2s;",
        "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
        "    }",
        "    .nav-item:hover {",
        "      background: var(--bg-hover);",
        "      color: var(--accent-primary);",
        "    }",
        "    .main-content {",
        "      flex: 1;",
        "      padding: 40px;",
        "      max-width: 1200px;",
        "    }",
        "    .container {",
        "      background: var(--bg-tertiary);",
        "      border-radius: 12px;",
        "      padding: 40px;",
        "      box-shadow: 0 8px 32px var(--shadow-color);",
        "      border: 1px solid var(--border-color);",
        "    }",
        "    h1 {",
        "      color: var(--accent-primary);",
        "      text-align: center;",
        "      margin-bottom: 40px;",
        "      font-size: 2.5em;",
        "    }",
        "    h2 {",
        "      color: var(--accent-secondary);",
        "      margin-top: 40px;",
        "      margin-bottom: 20px;",
        "      padding-bottom: 10px;",
        "      border-bottom: 2px solid var(--border-color);",
        "      font-size: 1.8em;",
        "      scroll-margin-top: 20px;",
        "    }",
        "    .item {",
        "      background: var(--bg-command);",
        "      border-left: 4px solid var(--accent-primary);",
        "      padding: 20px;",
        "      margin: 20px 0;",
        "      border-radius: 6px;",
        "      scroll-margin-top: 20px;",
        "      transition: all 0.3s ease;",
        "    }",
        "    .item.collapsed {",
        "      padding-bottom: 0;",
        "    }",
        "    .item-header {",
        "      cursor: pointer;",
        "      user-select: none;",
        "      display: flex;",
        "      align-items: center;",
        "      gap: 10px;",
        "    }",
        "    .item-header:hover .item-title {",
        "      color: var(--accent-secondary);",
        "    }",
        "    .item-icon {",
        "      font-size: 0.8em;",
        "      color: var(--accent-primary);",
        "      transition: transform 0.2s;",
        "    }",
        "    .item.collapsed .item-icon {",
        "      transform: rotate(-90deg);",
        "    }",
        "    .item-title {",
        "      color: var(--accent-primary);",
        "      font-size: 1.4em;",
        "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
        "      transition: color 0.2s;",
        "    }",
        "    .item-brief {",
        "      color: var(--text-primary);",
        "      margin-top: 10px;",
        "    }",
        "    .item-content {",
        "      transition: max-height 0.3s ease, opacity 0.3s ease, margin-top 0.3s ease;",
        "      overflow: hidden;",
        "      margin-top: 15px;",
        "    }",
        "    .item.collapsed .item-content {",
        "      max-height: 0 !important;",
        "      opacity: 0;",
        "      margin-top: 0;",
        "    }",
        "    .item-long {",
        "      color: var(--text-secondary);",
        "      margin: 15px 0;",
        "      padding: 15px;",
        "      background: var(--code-bg);",
        "      border-radius: 4px;",
        "    }",
        "    .badges {",
        "      margin: 15px 0;",
        "      display: flex;",
        "      gap: 8px;",
        "      flex-wrap: wrap;",
        "    }",
        "    .badge {",
        "      display: inline-block;",
        "      background: var(--bg-hover);",
        "      color: var(--accent-secondary);",
        "      padding: 5px 12px;",
        "      border-radius: 12px;",
        "      font-size: 0.85em;",
        "      border: 1px solid var(--border-color);",
        "    }",
        "    .badge.admin {",
        "      background: rgba(255, 100, 100, 0.2);",
        "      color: #ff6464;",
        "      border-color: rgba(255, 100, 100, 0.3);",
        "    }",
        "    [data-theme='light'] .badge.admin {",
        "      background: #fed7d7;",
        "      color: #c53030;",
        "      border-color: #feb2b2;",
        "    }",
        "    .examples {",
        "      margin-top: 15px;",
        "    }",
        "    .examples h4 {",
        "      color: var(--accent-primary);",
        "      font-size: 1em;",
        "      margin-bottom: 10px;",
        "    }",
        "    .example {",
        "      background: var(--code-bg);",
        "      padding: 10px 15px;",
        "      margin: 5px 0;",
        "      border-radius: 4px;",
        "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
        "      color: var(--code-text);",
        "      font-size: 0.95em;",
        "    }",
        "    code {",
        "      background: var(--code-bg);",
        "      padding: 2px 6px;",
        "      border-radius: 3px;",
        "      font-family: 'Cascadia Mono', 'Consolas', monospace;",
        "      color: var(--code-text);",
        "    }",
        "    .category-header { cursor: pointer; user-select: none; }",
        "    .category-header .category-icon { display: inline-block; transition: transform 0.2s ease; margin-right: 8px; font-size: 0.7em; }",
        "    .category.collapsed .category-icon { transform: rotate(-90deg); }",
        "    .category.collapsed .category-body { display: none; }",
        "    .view-state-control { display: flex; margin-bottom: 20px; border: 1px solid var(--border-color); border-radius: 8px; overflow: hidden; width: fit-content; }",
        "    .state-btn { padding: 8px 16px; background: transparent; color: var(--text-primary); border: none; border-right: 1px solid var(--border-color); cursor: pointer; font-size: 0.9em; transition: background 0.2s ease; }",
        "    .state-btn:last-child { border-right: none; }",
        "    .state-btn:hover { background: var(--bg-hover); }",
        "    .state-btn.active { background: var(--bg-command); color: var(--accent-primary); font-weight: 600; }",
        "    .hidden {",
        "      display: none;",
        "    }",
        "    .header-notice {",
        "      background: var(--bg-command);",
        "      border: 1px solid var(--border-color);",
        "      border-radius: 8px;",
        "      padding: 20px 25px;",
        "      margin-bottom: 20px;",
        "      color: var(--text-secondary);",
        "      line-height: 1.7;",
        "      text-align: center;",
        "    }",
        "    .header-notice strong {",
        "      color: var(--accent-primary);",
        "    }",
        "    .header-notice a {",
        "      color: var(--accent-primary);",
        "      text-decoration: none;",
        "      font-weight: 600;",
        "    }",
        "    .header-notice a:hover {",
        "      text-decoration: underline;",
        "    }",
        "    .access-notice {",
        "      background: var(--bg-command);",
        "      border: 1px solid var(--border-color);",
        "      border-left: 4px solid var(--accent-secondary);",
        "      border-radius: 6px;",
        "      padding: 20px;",
        "      margin-bottom: 30px;",
        "      color: var(--text-secondary);",
        "      line-height: 1.7;",
        "    }",
        "    .access-notice strong {",
        "      color: var(--accent-primary);",
        "    }",
        "    .help-list {",
        "      margin: 10px 0 10px 20px;",
        "      padding: 0;",
        "      list-style-type: disc;",
        "    }",
        "    .help-list li {",
        "      margin: 6px 0;",
        "      padding-left: 5px;",
        "      color: var(--text-secondary);",
        "    }",
        "    .item-long p {",
        "      margin: 8px 0;",
        "    }",
        "    .item-long strong {",
        "      color: var(--accent-primary);",
        "    }",
        "    @media (max-width: 768px) {",
        "      .layout { flex-direction: column; }",
        "      .sidebar {",
        "        width: 100%;",
        "        height: auto;",
        "        position: relative;",
        "        border-right: none;",
        "        border-bottom: 1px solid var(--border-color);",
        "      }",
        "      .main-content { padding: 20px; }",
        "    }",
        "  </style>",
        "</head>",
        "<body>",
        "  <div class='layout'>",
        "    <div class='sidebar'>",
        "      <div class='sidebar-header'>",
        "        <button class='theme-toggle' onclick='toggleTheme()'>🌓 Toggle Theme</button>",
        f"        <input type='text' class='search-box' placeholder='{escape_html(search_placeholder)}' oninput='searchItems(this.value)'>",
        "      </div>",
        "      <div id='nav-tree'></div>",
        "    </div>",
        "    <div class='main-content'>",
        "      <div class='container'>",
        f"        <h1>{escape_html(title)}</h1>",
        "        <div class='view-state-control'>",
        f"          <button class='state-btn' id='state-btn-1' onclick='setViewState(1)'>▶ {escape_html(labels[0])}</button>",
        f"          <button class='state-btn' id='state-btn-2' onclick='setViewState(2)'>▼ {escape_html(labels[1])}</button>",
        f"          <button class='state-btn' id='state-btn-3' onclick='setViewState(3)'>▼▼ {escape_html(labels[2])}</button>",
        "        </div>",
        "        <div id='content'>",
    ]

    # Header notice if provided (raw HTML, not escaped)
    if header_note:
        html_parts.append(f"          <div class='header-notice'>{header_note}</div>")

    # Access notice if provided (markdown-escaped)
    if access_note:
        html_parts.append(f"          <div class='access-notice'>{markdown_to_html(access_note)}</div>")

    # Content: categories as collapsible sections; items collapsed by default
    seen_slugs = set()
    for cat in categories:
        slug = _slug(cat.name) or "category"
        base, n = slug, 2
        while slug in seen_slugs:
            slug = f"{base}-{n}"
            n += 1
        seen_slugs.add(slug)
        html_parts.append(f"          <section class='category' id='cat-{slug}' data-category='{escape_html(cat.name)}'>")
        html_parts.append("            <h2 class='category-header' onclick='toggleCategory(this.parentElement)'>"
                          f"<span class='category-icon'>▼</span>{escape_html(cat.name)}</h2>")
        html_parts.append("            <div class='category-body'>")
        for it in cat.items:
            html_parts.append(f"            <div class='item collapsed' id='item-{escape_html(it.id)}' "
                              f"data-name='{escape_html(it.title.lower())}' data-category='{escape_html(cat.name)}'>")
            html_parts.append("              <div class='item-header' onclick='toggleItem(this.parentElement)'>")
            html_parts.append("                <span class='item-icon'>▼</span>")
            html_parts.append(f"                <div class='item-title'>{escape_html(it.title)}</div>")
            html_parts.append("              </div>")
            html_parts.append(f"              <div class='item-brief'>{markdown_to_html(it.brief)}</div>")
            html_parts.append(f"              <div class='item-content'>{it.details_html}</div>")
            html_parts.append("            </div>")
        html_parts.append("            </div>")
        html_parts.append("          </section>")

    html_parts.extend([
        "        </div>",
        "      </div>",
        "    </div>",
        "  </div>",
        "  <script>",
        # \u-escape angle brackets so hostile titles can't break out of the
        # <script> block (still valid JSON).
        "    const items = " + json.dumps(nav_json).replace("<", "\\u003c").replace(">", "\\u003e") + ";",
        "    const categories = [...new Set(items.map(i => i.category))];",
        "",
        "    // Theme toggle",
        "    function toggleTheme() {",
        "      const html = document.documentElement;",
        "      const currentTheme = html.getAttribute('data-theme');",
        "      const newTheme = currentTheme === 'light' ? 'dark' : 'light';",
        "      html.setAttribute('data-theme', newTheme);",
        "      localStorage.setItem('theme', newTheme);",
        "    }",
        "",
        "    // Load saved theme",
        "    const savedTheme = localStorage.getItem('theme') || 'dark';",
        "    document.documentElement.setAttribute('data-theme', savedTheme);",
        "",
        "    // Build navigation tree",
        "    function buildNavTree() {",
        "      const navTree = document.getElementById('nav-tree');",
        "      const grouped = {};",
        "      ",
        "      items.forEach(item => {",
        "        if (!grouped[item.category]) grouped[item.category] = [];",
        "        grouped[item.category].push(item);",
        "      });",
        "      ",
        "      categories.forEach(cat => {",
        "        if (!grouped[cat]) return;",
        "        ",
        "        const catDiv = document.createElement('div');",
        "        catDiv.className = 'nav-category';",
        "        ",
        "        const catTitle = document.createElement('div');",
        "        catTitle.className = 'nav-category-title';",
        # Build with createElement/textContent — cat is untrusted (e.g. Discord
        # category names in the channel guide) and must never hit innerHTML.
        "        const catIcon = document.createElement('span');",
        "        catIcon.className = 'nav-category-icon';",
        "        catIcon.textContent = '▼';",
        "        catTitle.appendChild(catIcon);",
        "        catTitle.appendChild(document.createTextNode(cat));",
        "        catTitle.onclick = (e) => {",
        "          catDiv.classList.toggle('collapsed');",
        "        };",
        "        ",
        "        const itemsDiv = document.createElement('div');",
        "        itemsDiv.className = 'nav-items';",
        "        ",
        "        grouped[cat].forEach(item => {",
        "          const navItem = document.createElement('div');",
        "          navItem.className = 'nav-item';",
        "          navItem.textContent = item.title;",
        "          navItem.onclick = () => {",
        "            const itemEl = document.getElementById(`item-${item.id}`);",
        "            if (itemEl) {",
        "              const sec = itemEl.closest('.category');",
        "              if (sec) sec.classList.remove('collapsed');",
        "              itemEl.scrollIntoView({ behavior: 'smooth', block: 'start' });",
        "              itemEl.classList.remove('collapsed');",
        "              updateItemContentHeight(itemEl);",
        "              clearActiveStateButton();",
        "            }",
        "          };",
        "          itemsDiv.appendChild(navItem);",
        "        });",
        "        ",
        "        // Set initial max-height for nav items",
        "        setTimeout(() => {",
        "          itemsDiv.style.maxHeight = itemsDiv.scrollHeight + 'px';",
        "        }, 0);",
        "        ",
        "        catDiv.appendChild(catTitle);",
        "        catDiv.appendChild(itemsDiv);",
        "        navTree.appendChild(catDiv);",
        "      });",
        "    }",
        "",
        "    function updateItemContentHeight(el) {",
        "      const content = el.querySelector('.item-content');",
        "      if (!content) return;",
        "      content.style.maxHeight = el.classList.contains('collapsed') ? '0' : content.scrollHeight + 'px';",
        "    }",
        "",
        "    function toggleItem(el) {",
        "      el.classList.toggle('collapsed');",
        "      updateItemContentHeight(el);",
        "      clearActiveStateButton();",
        "    }",
        "",
        "    function toggleCategory(catEl) {",
        "      catEl.classList.toggle('collapsed');",
        "      clearActiveStateButton();",
        "    }",
        "",
        "    function clearActiveStateButton() {",
        "      document.querySelectorAll('.state-btn').forEach(b => b.classList.remove('active'));",
        "    }",
        "",
        "    function setViewState(state) {",
        "      document.querySelectorAll('.category').forEach(cat => {",
        "        cat.classList.toggle('collapsed', state === 1);",
        "      });",
        "      document.querySelectorAll('.item').forEach(el => {",
        "        el.classList.toggle('collapsed', state !== 3);",
        "        updateItemContentHeight(el);",
        "      });",
        "      clearActiveStateButton();",
        "      const btn = document.getElementById('state-btn-' + state);",
        "      if (btn) btn.classList.add('active');",
        "    }",
        "",
        "    function searchItems(query) {",
        "      const q = query.toLowerCase();",
        "      const itemEls = document.querySelectorAll('.item');",
        "      const navItems = document.querySelectorAll('.nav-item');",
        "      if (!q) {",
        "        itemEls.forEach(el => el.classList.remove('hidden'));",
        "        navItems.forEach(el => el.classList.remove('hidden'));",
        "        document.querySelectorAll('.category').forEach(sec => sec.classList.remove('hidden'));",
        "        return;",
        "      }",
        "      itemEls.forEach(el => {",
        "        const name = el.getAttribute('data-name');",
        "        const briefEl = el.querySelector('.item-brief');",
        "        const brief = briefEl ? briefEl.textContent.toLowerCase() : '';",
        "        if (name.includes(q) || brief.includes(q)) {",
        # Un-collapse the category BEFORE measuring the item: a collapsed
        # category has display:none, so scrollHeight would measure 0.
        "          const sec = el.closest('.category');",
        "          if (sec) sec.classList.remove('collapsed');",
        "          el.classList.remove('hidden', 'collapsed');",
        "          updateItemContentHeight(el);",
        "        } else {",
        "          el.classList.add('hidden');",
        "        }",
        "      });",
        "      navItems.forEach(el => el.classList.toggle('hidden', !el.textContent.toLowerCase().includes(q)));",
        "      document.querySelectorAll('.category').forEach(sec => {",
        "        const hasVisible = sec.querySelector('.item:not(.hidden)') !== null;",
        "        sec.classList.toggle('hidden', !hasVisible);",
        "      });",
        "    }",
        "",
        "    // Initialize",
        "    buildNavTree();",
        "    setViewState(2);",
        "  </script>",
        "</body>",
        "</html>",
    ])

    return "\n".join(html_parts)
