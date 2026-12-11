"""Regression: tool-enabled litellm calls must not fail on a missing `mcp` package.

litellm 1.106.x imports its MCP gateway handler (``mcp.types``) inside
``completion()`` whenever ``tools`` is non-empty. Production ran without the
``mcp`` package, so every Gemini/Anthropic chat that carried tool schemas
failed with ``APIConnectionError: No module named 'mcp'``. requirements.txt
now installs ``litellm[mcp]``; this test proves the tools path resolves.
``mock_response`` keeps the call offline.
"""

import pytest

litellm = pytest.importorskip("litellm")

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_time",
            "description": "Return the current time.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    ["gemini/gemini-3.5-flash", "anthropic/claude-opus-5", "openai/gpt-5.6-mini"],
)
async def test_acompletion_with_tools_does_not_need_missing_modules(model):
    resp = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": "hi"}],
        tools=TOOLS,
        mock_response="ok",
    )
    assert resp.choices[0].message.content == "ok"
