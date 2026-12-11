"""Tests for HTML escaping in personality exports (stored XSS hardening)."""

from datetime import datetime, timezone

from app.personality_export import generate_personalities_html


def _personality(
    p_id=1,
    name="Helper",
    desc="A helpful assistant",
    prompt="You are helpful.",
    model=None,
    temp=0.7,
    search_method=None,
    enable_search=False,
    enable_tools=False,
    created_at="2026-01-01 00:00:00",
    updated_at="2026-01-02 00:00:00",
):
    return (
        p_id, name, desc, prompt, model, temp,
        search_method, enable_search, enable_tools, created_at, updated_at,
    )


GENERATED_AT = datetime(2026, 7, 11, 12, 0, 0, tzinfo=timezone.utc)


def _render(**overrides):
    guild_name = overrides.pop("guild_name", "Test Guild")
    return generate_personalities_html(
        [_personality(**overrides)], guild_name=guild_name, generated_at=GENERATED_AT
    )


def test_script_tag_in_name_is_escaped():
    html = _render(name="<script>alert('name')</script>")
    assert "<script>alert('name')</script>" not in html
    assert "&lt;script&gt;alert(&#x27;name&#x27;)&lt;/script&gt;" in html


def test_script_tag_in_description_and_prompt_is_escaped():
    html = _render(
        desc="<script>alert('desc')</script>",
        prompt="<script>alert('prompt')</script>",
    )
    assert "<script>alert(" not in html
    assert html.count("&lt;script&gt;alert(") == 2


def test_event_handler_attribute_breakout_is_neutralized():
    html = _render(name='"><img src=x onerror="alert(1)">')
    assert '<img src=x onerror="alert(1)">' not in html
    assert "&quot;&gt;&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in html


def test_quotes_are_escaped_in_attribute_context():
    html = _render(name="it's a \"test\"")
    assert "it&#x27;s a &quot;test&quot;" in html
    assert "it's a \"test\"" not in html


def test_malformed_tag_is_escaped():
    html = _render(desc="<img src=x onerror=alert(1)")
    assert "<img src=x onerror=alert(1)" not in html
    assert "&lt;img src=x onerror=alert(1)" in html


def test_model_value_is_escaped():
    html = _render(model="<svg onload=alert(1)>")
    assert "<svg onload=alert(1)>" not in html
    assert "&lt;svg onload=alert(1)&gt;" in html


def test_id_and_timestamps_are_escaped():
    html = _render(
        p_id="7<script>alert(1)</script>",
        created_at="<b onmouseover=alert(1)>now</b>",
        updated_at="</span><script>alert(2)</script>",
    )
    assert "<script>alert(1)</script>" not in html
    assert "<b onmouseover=alert(1)>" not in html
    assert "</span><script>alert(2)</script>" not in html
    assert "ID: 7&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "Created: &lt;b onmouseover=alert(1)&gt;now&lt;/b&gt;" in html
    assert "Updated: &lt;/span&gt;&lt;script&gt;alert(2)&lt;/script&gt;" in html


def test_guild_name_is_escaped_in_title_and_header():
    html = _render(guild_name='</title><script>alert("guild")</script>')
    assert '<script>alert("guild")</script>' not in html
    assert html.count("&lt;/title&gt;&lt;script&gt;alert(&quot;guild&quot;)&lt;/script&gt;") == 2


def test_benign_values_render_intact():
    html = _render()
    assert "Helper" in html
    assert "A helpful assistant" in html
    assert "You are helpful." in html
    assert "Created: 2026-01-01 00:00:00" in html
    assert "AI Personalities - Test Guild" in html
