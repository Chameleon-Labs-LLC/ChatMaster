"""Personality export generators for HTML and PDF formats.

Uses ChameleonLabs branding with theme switching support.
"""

import base64
import io
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Optional

from app.time_utils import utcnow


def _escape(value: object) -> str:
    """Escape a dynamic value for safe use in HTML text or attributes."""
    return escape(str(value), quote=True)


def model_display_with_resolution(model) -> str:
    """Render a stored model value, resolving family refs for display.

    'anthropic/opus' -> 'anthropic/opus → claude-opus-4-8 (tracks latest)'
    """
    if not model:
        return "Default"
    from app.model_config import parse_family_ref, resolve_family_ref
    if parse_family_ref(model):
        resolved = resolve_family_ref(model)
        if resolved:
            concrete = resolved.split("/", 1)[-1]
            return f"{model} → {concrete} (tracks latest)"
    return model


def _get_logo_base64() -> str:
    """Get the logo as base64 encoded string for embedding in HTML."""
    logo_path = Path(__file__).parent.parent / "assets" / "chameleon_labs_logo.png"
    if logo_path.exists():
        with open(logo_path, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")
    return ""


def _get_css_styles() -> str:
    """Get the CSS styles matching ChameleonLabs branding."""
    return """
    :root {
      /* Dark mode (default) - ChameleonLabs brand */
      --bg-primary: #0A0E27;
      --bg-secondary: #1a1e3f;
      --bg-tertiary: rgba(15, 15, 40, 0.95);
      --bg-card: rgba(0, 212, 255, 0.08);
      --bg-hover: rgba(0, 212, 255, 0.15);
      --text-primary: #ffffff;
      --text-secondary: #a0d0d7;
      --text-muted: #6b7280;
      --accent-cyan: #00D4FF;
      --accent-magenta: #FF1493;
      --accent-purple: #9C27B0;
      --accent-green: #4CAF50;
      --border-color: rgba(0, 212, 255, 0.25);
      --shadow-color: rgba(0, 212, 255, 0.15);
      --code-bg: rgba(0, 212, 255, 0.1);
      --code-text: #00ff88;
      --gradient-start: #FF1493;
      --gradient-mid: #00D4FF;
      --gradient-end: #4CAF50;
    }

    [data-theme='light'] {
      --bg-primary: #f5f7fa;
      --bg-secondary: #e8ecf4;
      --bg-tertiary: #ffffff;
      --bg-card: #f8fafc;
      --bg-hover: rgba(0, 150, 200, 0.1);
      --text-primary: #0A0E27;
      --text-secondary: #4a5568;
      --text-muted: #718096;
      --accent-cyan: #0099CC;
      --accent-magenta: #D81B60;
      --accent-purple: #7B1FA2;
      --accent-green: #388E3C;
      --border-color: #e2e8f0;
      --shadow-color: rgba(0, 0, 0, 0.1);
      --code-bg: #edf2f7;
      --code-text: #276749;
      --gradient-start: #D81B60;
      --gradient-mid: #0099CC;
      --gradient-end: #388E3C;
    }

    * {
      margin: 0;
      padding: 0;
      box-sizing: border-box;
    }

    body {
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      background: linear-gradient(135deg, var(--bg-primary) 0%, var(--bg-secondary) 100%);
      color: var(--text-primary);
      line-height: 1.6;
      min-height: 100vh;
      transition: background 0.3s ease, color 0.3s ease;
    }

    .header {
      background: var(--bg-tertiary);
      border-bottom: 1px solid var(--border-color);
      padding: 20px 40px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      position: sticky;
      top: 0;
      z-index: 100;
      backdrop-filter: blur(10px);
    }

    .header-left {
      display: flex;
      align-items: center;
      gap: 16px;
    }

    .logo {
      height: 48px;
      width: auto;
    }

    .header-title {
      font-size: 1.5em;
      font-weight: 700;
      background: linear-gradient(90deg, var(--gradient-start), var(--gradient-mid), var(--gradient-end));
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      background-clip: text;
    }

    .header-subtitle {
      font-size: 0.9em;
      color: var(--text-secondary);
    }

    .theme-toggle {
      background: linear-gradient(135deg, var(--accent-cyan), var(--accent-magenta));
      color: white;
      border: none;
      padding: 10px 20px;
      border-radius: 25px;
      cursor: pointer;
      font-size: 0.95em;
      font-weight: 500;
      box-shadow: 0 4px 15px var(--shadow-color);
      transition: all 0.3s ease;
    }

    .theme-toggle:hover {
      transform: translateY(-2px);
      box-shadow: 0 6px 20px var(--shadow-color);
    }

    .main-content {
      max-width: 1200px;
      margin: 0 auto;
      padding: 40px;
    }

    .stats-bar {
      display: flex;
      gap: 20px;
      margin-bottom: 30px;
      flex-wrap: wrap;
    }

    .stat-card {
      background: var(--bg-tertiary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 20px 30px;
      flex: 1;
      min-width: 150px;
      text-align: center;
    }

    .stat-value {
      font-size: 2em;
      font-weight: 700;
      color: var(--accent-cyan);
    }

    .stat-label {
      font-size: 0.85em;
      color: var(--text-secondary);
      text-transform: uppercase;
      letter-spacing: 0.5px;
    }

    .personality-grid {
      display: grid;
      gap: 24px;
    }

    .personality-card {
      background: var(--bg-tertiary);
      border: 1px solid var(--border-color);
      border-radius: 16px;
      padding: 0;
      overflow: hidden;
      transition: all 0.3s ease;
      box-shadow: 0 4px 20px var(--shadow-color);
    }

    .personality-card:hover {
      transform: translateY(-4px);
      box-shadow: 0 8px 30px var(--shadow-color);
      border-color: var(--accent-cyan);
    }

    .card-header {
      background: linear-gradient(135deg, var(--bg-card), transparent);
      padding: 24px;
      border-bottom: 1px solid var(--border-color);
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
    }

    .card-header-left {
      flex: 1;
    }

    .personality-name {
      font-size: 1.5em;
      font-weight: 700;
      color: var(--accent-cyan);
      margin-bottom: 8px;
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .personality-name::before {
      content: '\\1F3AD';
      font-size: 0.9em;
    }

    .personality-desc {
      color: var(--text-secondary);
      font-size: 1em;
    }

    .personality-id {
      background: var(--bg-card);
      color: var(--text-muted);
      padding: 6px 12px;
      border-radius: 20px;
      font-size: 0.8em;
      font-family: 'Fira Code', 'Cascadia Mono', monospace;
    }

    .card-body {
      padding: 24px;
    }

    .info-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }

    .info-item {
      background: var(--bg-card);
      border-radius: 10px;
      padding: 14px 18px;
    }

    .info-label {
      font-size: 0.75em;
      color: var(--text-muted);
      text-transform: uppercase;
      letter-spacing: 0.5px;
      margin-bottom: 4px;
    }

    .info-value {
      font-size: 1em;
      color: var(--text-primary);
      font-weight: 500;
    }

    .info-value.enabled {
      color: var(--accent-green);
    }

    .info-value.disabled {
      color: var(--text-muted);
    }

    .system-prompt-section {
      margin-top: 16px;
    }

    .system-prompt-label {
      font-size: 0.85em;
      color: var(--accent-magenta);
      font-weight: 600;
      margin-bottom: 10px;
      display: flex;
      align-items: center;
      gap: 8px;
    }

    .system-prompt-label::before {
      content: '\\1F4DD';
    }

    .system-prompt {
      background: var(--code-bg);
      border: 1px solid var(--border-color);
      border-radius: 10px;
      padding: 18px;
      font-family: 'Fira Code', 'Cascadia Mono', 'Consolas', monospace;
      font-size: 0.9em;
      color: var(--code-text);
      white-space: pre-wrap;
      word-break: break-word;
      max-height: 300px;
      overflow-y: auto;
      line-height: 1.5;
    }

    .card-footer {
      background: var(--bg-card);
      padding: 14px 24px;
      border-top: 1px solid var(--border-color);
      display: flex;
      justify-content: space-between;
      font-size: 0.8em;
      color: var(--text-muted);
    }

    .footer {
      background: var(--bg-tertiary);
      border-top: 1px solid var(--border-color);
      padding: 30px 40px;
      margin-top: 60px;
      text-align: center;
    }

    .footer-brand {
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 12px;
      margin-bottom: 10px;
    }

    .footer-logo {
      height: 32px;
      width: auto;
    }

    .footer-text {
      font-size: 1em;
      font-weight: 600;
      background: linear-gradient(90deg, var(--gradient-start), var(--gradient-mid), var(--gradient-end));
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      background-clip: text;
    }

    .footer-meta {
      color: var(--text-muted);
      font-size: 0.85em;
    }

    /* Custom scrollbar */
    ::-webkit-scrollbar {
      width: 8px;
      height: 8px;
    }

    ::-webkit-scrollbar-track {
      background: var(--bg-primary);
    }

    ::-webkit-scrollbar-thumb {
      background: var(--accent-cyan);
      border-radius: 4px;
    }

    ::-webkit-scrollbar-thumb:hover {
      background: var(--accent-magenta);
    }

    /* Print styles */
    @media print {
      .theme-toggle { display: none; }
      .header { position: relative; }
      body { background: white; color: black; }
      .personality-card { break-inside: avoid; }
    }

    /* Responsive */
    @media (max-width: 768px) {
      .header {
        flex-direction: column;
        gap: 16px;
        padding: 16px 20px;
      }
      .main-content {
        padding: 20px;
      }
      .stats-bar {
        flex-direction: column;
      }
      .info-grid {
        grid-template-columns: 1fr;
      }
    }
"""


def _get_theme_script() -> str:
    """Get the JavaScript for theme switching."""
    return """
    function toggleTheme() {
      const html = document.documentElement;
      const currentTheme = html.getAttribute('data-theme');
      const newTheme = currentTheme === 'light' ? 'dark' : 'light';
      html.setAttribute('data-theme', newTheme);
      localStorage.setItem('chatmaster-theme', newTheme);
      updateThemeButton(newTheme);
    }

    function updateThemeButton(theme) {
      const btn = document.querySelector('.theme-toggle');
      if (btn) {
        btn.textContent = theme === 'light' ? '\\u263E Dark Mode' : '\\u2600 Light Mode';
      }
    }

    // Load saved theme or default to dark
    document.addEventListener('DOMContentLoaded', function() {
      const savedTheme = localStorage.getItem('chatmaster-theme') || 'dark';
      document.documentElement.setAttribute('data-theme', savedTheme);
      updateThemeButton(savedTheme);
    });
"""


def generate_personalities_html(
    personalities: list[tuple],
    guild_name: str = "Chameleon Labs",
    generated_at: Optional[datetime] = None
) -> str:
    """Generate HTML document for all personalities.

    Args:
        personalities: List of personality tuples from database
            (id, name, description, system_prompt, model, temperature,
             search_method, enable_search, enable_tools, created_at, updated_at)
        guild_name: Name of the Discord guild/server
        generated_at: Timestamp for generation (defaults to now)

    Returns:
        Complete HTML document as string
    """
    if generated_at is None:
        generated_at = utcnow()

    logo_b64 = _get_logo_base64()
    logo_html = f'<img src="data:image/png;base64,{logo_b64}" alt="Chameleon Labs" class="logo">' if logo_b64 else ""
    footer_logo_html = f'<img src="data:image/png;base64,{logo_b64}" alt="Chameleon Labs" class="footer-logo">' if logo_b64 else ""

    # Build personality cards
    personality_cards = []
    for p in personalities:
        p_id, name, desc, prompt, model, temp, search_method, enable_search, enable_tools, created_at, updated_at = p

        name_escaped = _escape(name or "")
        id_escaped = _escape(p_id)
        model_escaped = _escape(model_display_with_resolution(model))
        temp_display = _escape(f"{temp:.1f}" if temp is not None else "0.7")
        search_display = "Enabled" if enable_search else "Disabled"
        search_class = "enabled" if enable_search else "disabled"
        tools_display = "Enabled" if enable_tools else "Disabled"
        tools_class = "enabled" if enable_tools else "disabled"
        created_escaped = _escape(created_at or "Unknown")
        updated_escaped = _escape(updated_at or "Unknown")
        prompt_escaped = _escape(prompt or "")
        desc_escaped = _escape(desc or "No description")

        card = f"""
    <div class="personality-card">
      <div class="card-header">
        <div class="card-header-left">
          <div class="personality-name">{name_escaped}</div>
          <div class="personality-desc">{desc_escaped}</div>
        </div>
        <div class="personality-id">ID: {id_escaped}</div>
      </div>
      <div class="card-body">
        <div class="info-grid">
          <div class="info-item">
            <div class="info-label">Model</div>
            <div class="info-value">{model_escaped}</div>
          </div>
          <div class="info-item">
            <div class="info-label">Temperature</div>
            <div class="info-value">{temp_display}</div>
          </div>
          <div class="info-item">
            <div class="info-label">Web Search</div>
            <div class="info-value {search_class}">{search_display}</div>
          </div>
          <div class="info-item">
            <div class="info-label">Tools</div>
            <div class="info-value {tools_class}">{tools_display}</div>
          </div>
        </div>
        <div class="system-prompt-section">
          <div class="system-prompt-label">System Prompt</div>
          <div class="system-prompt">{prompt_escaped}</div>
        </div>
      </div>
      <div class="card-footer">
        <span>Created: {created_escaped}</span>
        <span>Updated: {updated_escaped}</span>
      </div>
    </div>
"""
        personality_cards.append(card)

    cards_html = "\n".join(personality_cards)
    guild_escaped = _escape(guild_name)
    total_count = len(personalities)
    search_enabled_count = sum(1 for p in personalities if p[7])
    tools_enabled_count = sum(1 for p in personalities if p[8])

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>AI Personalities - {guild_escaped}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Fira+Code:wght@400;500&family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>{_get_css_styles()}</style>
</head>
<body>
  <header class="header">
    <div class="header-left">
      {logo_html}
      <div>
        <div class="header-title">AI Personalities</div>
        <div class="header-subtitle">{guild_escaped}</div>
      </div>
    </div>
    <button class="theme-toggle" onclick="toggleTheme()">Light Mode</button>
  </header>

  <main class="main-content">
    <div class="stats-bar">
      <div class="stat-card">
        <div class="stat-value">{total_count}</div>
        <div class="stat-label">Personalities</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{search_enabled_count}</div>
        <div class="stat-label">Search Enabled</div>
      </div>
      <div class="stat-card">
        <div class="stat-value">{tools_enabled_count}</div>
        <div class="stat-label">Tools Enabled</div>
      </div>
    </div>

    <div class="personality-grid">
      {cards_html}
    </div>
  </main>

  <footer class="footer">
    <div class="footer-brand">
      {footer_logo_html}
      <span class="footer-text">Chameleon Labs</span>
    </div>
    <div class="footer-meta">Generated on {generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}</div>
  </footer>

  <script>{_get_theme_script()}</script>
</body>
</html>
"""
    return html


def generate_personalities_pdf(
    personalities: list[tuple],
    guild_name: str = "Chameleon Labs",
    generated_at: Optional[datetime] = None
) -> Optional[bytes]:
    """Generate PDF document for all personalities.

    Requires weasyprint or reportlab to be installed.

    Args:
        personalities: List of personality tuples from database
        guild_name: Name of the Discord guild/server
        generated_at: Timestamp for generation (defaults to now)

    Returns:
        PDF bytes or None if generation fails
    """
    if generated_at is None:
        generated_at = utcnow()

    # Try weasyprint first (better quality)
    try:
        from weasyprint import HTML, CSS

        # Generate HTML with print-friendly styles
        html_content = generate_personalities_html(personalities, guild_name, generated_at)

        # Add print-specific CSS
        print_css = CSS(string="""
            @page {
                size: A4;
                margin: 1cm;
            }
            body {
                background: white !important;
                color: #333 !important;
            }
            .theme-toggle { display: none !important; }
            .header { position: relative !important; background: #f5f5f5 !important; }
            .personality-card {
                break-inside: avoid;
                page-break-inside: avoid;
                border: 1px solid #ddd !important;
                margin-bottom: 20px;
            }
            .system-prompt {
                background: #f8f8f8 !important;
                color: #333 !important;
                max-height: none !important;
            }
            :root {
                --bg-primary: #ffffff !important;
                --bg-secondary: #f5f5f5 !important;
                --bg-tertiary: #ffffff !important;
                --text-primary: #333333 !important;
                --text-secondary: #555555 !important;
                --accent-cyan: #0099CC !important;
                --accent-magenta: #D81B60 !important;
                --border-color: #dddddd !important;
            }
        """)

        html_doc = HTML(string=html_content)
        pdf_bytes = html_doc.write_pdf(stylesheets=[print_css])
        return pdf_bytes

    except ImportError:
        pass

    # Fall back to reportlab
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import cm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        from reportlab.platypus import Image as RLImage

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=1.5*cm, leftMargin=1.5*cm, topMargin=1.5*cm, bottomMargin=1.5*cm)

        styles = getSampleStyleSheet()
        styles.add(ParagraphStyle(
            name='PersonalityTitle',
            parent=styles['Heading2'],
            textColor=colors.HexColor('#0099CC'),
            spaceAfter=6
        ))
        styles.add(ParagraphStyle(
            name='PersonalityDesc',
            parent=styles['Normal'],
            textColor=colors.HexColor('#555555'),
            spaceAfter=12
        ))
        styles.add(ParagraphStyle(
            name='PromptStyle',
            parent=styles['Code'],
            fontSize=8,
            leading=10,
            textColor=colors.HexColor('#333333'),
            backColor=colors.HexColor('#f5f5f5')
        ))

        elements = []

        # Title
        title_style = ParagraphStyle(
            name='MainTitle',
            parent=styles['Title'],
            textColor=colors.HexColor('#0099CC'),
            spaceAfter=20
        )
        elements.append(Paragraph(f"AI Personalities - {_escape(guild_name)}", title_style))
        elements.append(Paragraph(f"Generated: {generated_at.strftime('%Y-%m-%d %H:%M:%S UTC')}", styles['Normal']))
        elements.append(Spacer(1, 20))

        # Personalities
        for p in personalities:
            p_id, name, desc, prompt, model, temp, search_method, enable_search, enable_tools, created_at, updated_at = p

            elements.append(Paragraph(f"{_escape(name or '')} (ID: {_escape(p_id)})", styles['PersonalityTitle']))
            elements.append(Paragraph(_escape(desc or "No description"), styles['PersonalityDesc']))

            # Info table
            model_display = model_display_with_resolution(model)
            temp_display = f"{temp:.1f}" if temp is not None else "0.7"

            info_data = [
                ['Model:', model_display, 'Temperature:', temp_display],
                ['Web Search:', 'Enabled' if enable_search else 'Disabled', 'Tools:', 'Enabled' if enable_tools else 'Disabled'],
            ]

            info_table = Table(info_data, colWidths=[2.5*cm, 4*cm, 2.5*cm, 4*cm])
            info_table.setStyle(TableStyle([
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('TEXTCOLOR', (0, 0), (0, -1), colors.HexColor('#666666')),
                ('TEXTCOLOR', (2, 0), (2, -1), colors.HexColor('#666666')),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ]))
            elements.append(info_table)
            elements.append(Spacer(1, 10))

            # System prompt
            elements.append(Paragraph("<b>System Prompt:</b>", styles['Normal']))
            prompt_text = _escape(prompt or "")
            # Truncate very long prompts for PDF
            if len(prompt_text) > 2000:
                prompt_text = prompt_text[:2000] + "... [truncated]"
            elements.append(Paragraph(prompt_text, styles['PromptStyle']))
            elements.append(Spacer(1, 20))

        # Footer
        elements.append(Spacer(1, 30))
        footer_style = ParagraphStyle(
            name='Footer',
            parent=styles['Normal'],
            textColor=colors.HexColor('#999999'),
            alignment=1
        )
        elements.append(Paragraph("Chameleon Labs", footer_style))

        doc.build(elements)
        return buffer.getvalue()

    except ImportError:
        return None


def split_for_discord(text: str, max_length: int = 1900) -> list[str]:
    """Split text into chunks suitable for Discord messages.

    Prefers natural break points: paragraphs > newlines > words > hard breaks.

    Args:
        text: Text to split
        max_length: Maximum length per chunk (default 1900 to leave room for formatting)

    Returns:
        List of text chunks
    """
    if len(text) <= max_length:
        return [text]

    chunks = []
    current_chunk = ""

    # Try to split on newlines first
    lines = text.split("\n")

    for line in lines:
        if len(current_chunk) + len(line) + 1 <= max_length:
            current_chunk += line + "\n"
        else:
            if current_chunk:
                chunks.append(current_chunk.rstrip())
            # If a single line is too long, split it at word boundaries
            if len(line) > max_length:
                while len(line) > max_length:
                    # Find a good break point (prefer word boundaries)
                    segment = line[:max_length]
                    space_pos = segment.rfind(' ')
                    if space_pos > max_length // 3:
                        # Break at word boundary
                        chunks.append(line[:space_pos].rstrip())
                        line = line[space_pos + 1:].lstrip()
                    else:
                        # Hard break as last resort
                        chunks.append(segment)
                        line = line[max_length:]
                current_chunk = line + "\n" if line else ""
            else:
                current_chunk = line + "\n"

    if current_chunk.strip():
        chunks.append(current_chunk.rstrip())

    return chunks


def format_personality_for_discord(
    personality: tuple,
    include_prompt: bool = True,
    max_prompt_length: int = 800
) -> str:
    """Format a single personality for Discord display.

    Args:
        personality: Personality tuple from database
        include_prompt: Whether to include the system prompt
        max_prompt_length: Maximum length for system prompt display

    Returns:
        Formatted string for Discord
    """
    p_id, name, desc, prompt, model, temp, search_method, enable_search, enable_tools, created_at, updated_at = personality

    lines = [
        f"## {name}",
        f"*{desc or 'No description'}*",
        "",
        f"**ID:** {p_id}",
        f"**Model:** {model_display_with_resolution(model)}",
        f"**Temperature:** {temp:.1f}" if temp is not None else "**Temperature:** 0.7",
        f"**Web Search:** {'Enabled' if enable_search else 'Disabled'}",
        f"**Tools:** {'Enabled' if enable_tools else 'Disabled'}",
    ]

    if include_prompt and prompt:
        prompt_display = prompt
        if len(prompt) > max_prompt_length:
            prompt_display = prompt[:max_prompt_length] + "... [truncated]"
        lines.extend([
            "",
            "**System Prompt:**",
            f"```{prompt_display}```"
        ])

    return "\n".join(lines)
