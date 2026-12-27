"""Tests for app.tool_pipeline — core data types, ToolRegistry, and AgentLoop."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, call

import pytest

from app.tool_pipeline import (
    AgentLoop,
    AgentLoopResult,
    ToolCallRecord,
    ToolContext,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
)


# ---------------------------------------------------------------------------
# Helpers to build mock LiteLLM responses
# ---------------------------------------------------------------------------


def _make_tool_call(name: str, arguments: dict, call_id: str = "call_1") -> dict:
    """Build a single tool_call dict matching the OpenAI chat-completion format."""
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments),
        },
    }


def _make_litellm_response(
    content: Optional[str] = None,
    tool_calls: Optional[List[dict]] = None,
    finish_reason: str = "stop",
) -> dict:
    """Build a minimal LiteLLM / OpenAI chat-completion response dict."""
    message: Dict[str, Any] = {"role": "assistant"}
    if content is not None:
        message["content"] = content
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "choices": [
            {
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
    }


# ===================================================================
# Part 1 — Data-type tests
# ===================================================================


class TestToolResult:
    def test_tool_result_success(self):
        r = ToolResult(content="ok", status="success")
        assert r.content == "ok"
        assert r.status == "success"
        assert r.deferred_action is None
        assert r.metadata is None

    def test_tool_result_with_deferred(self):
        action = {"type": "send_dm", "user_id": 42}
        r = ToolResult(content="queued", status="success", deferred_action=action)
        assert r.deferred_action == action

    def test_tool_result_error(self):
        r = ToolResult(content="boom", status="error")
        assert r.status == "error"
        assert r.content == "boom"


class TestToolContext:
    def test_tool_context_defaults(self):
        ctx = ToolContext()
        assert ctx.channel_id is None
        assert ctx.guild_id is None
        assert ctx.user_id is None
        assert ctx.discord_channel is None
        assert ctx.storage is None
        assert ctx.attachment_cache is None

    def test_tool_context_with_values(self):
        ctx = ToolContext(channel_id=1, guild_id=2, user_id=3, storage="fake_storage")
        assert ctx.channel_id == 1
        assert ctx.guild_id == 2
        assert ctx.user_id == 3
        assert ctx.storage == "fake_storage"


class TestToolCallRecord:
    def test_tool_call_record(self):
        rec = ToolCallRecord(
            name="search", arguments={"q": "hello"}, result_status="success", duration_ms=42.5
        )
        assert rec.name == "search"
        assert rec.arguments == {"q": "hello"}
        assert rec.result_status == "success"
        assert rec.duration_ms == 42.5


class TestAgentLoopResult:
    def test_agent_loop_result_defaults(self):
        r = AgentLoopResult(
            text="answer", deferred_actions=[], iterations=1, tool_calls_made=[]
        )
        assert r.text == "answer"
        assert r.hit_limit is False
        assert r.thinking_content is None

    def test_agent_loop_result_hit_limit(self):
        r = AgentLoopResult(
            text="partial",
            deferred_actions=[],
            iterations=5,
            tool_calls_made=[],
            hit_limit=True,
            thinking_content="chain of thought",
        )
        assert r.hit_limit is True
        assert r.thinking_content == "chain of thought"


# ===================================================================
# Part 2 — ToolRegistry tests
# ===================================================================


class TestToolRegistry:
    def test_registry_register_decorator(self):
        reg = ToolRegistry()

        @reg.register(
            name="ping",
            description="Ping tool",
            parameters={"type": "object", "properties": {}},
        )
        async def ping(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="pong", status="success")

        assert "ping" in reg.tools
        assert reg.tools["ping"].name == "ping"
        assert reg.tools["ping"].description == "Ping tool"
        assert reg.tools["ping"].execution_mode == "inline"
        # The original function is still callable
        assert callable(ping)

    def test_registry_get_openai_schemas(self):
        reg = ToolRegistry()

        @reg.register(
            name="search",
            description="Search something",
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        )
        async def search(*, query: str, ctx: ToolContext) -> ToolResult:
            return ToolResult(content=query, status="success")

        schemas = reg.get_openai_schemas()
        assert len(schemas) == 1
        schema = schemas[0]
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "search"
        assert schema["function"]["description"] == "Search something"
        assert "query" in schema["function"]["parameters"]["properties"]

    def test_registry_get_openai_schemas_excludes_deferred_only_when_asked(self):
        """By default, both inline and deferred tools appear in schemas."""
        reg = ToolRegistry()

        @reg.register(
            name="inline_tool",
            description="Runs inline",
            parameters={"type": "object", "properties": {}},
            execution_mode="inline",
        )
        async def inline_tool(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="ok", status="success")

        @reg.register(
            name="deferred_tool",
            description="Runs later",
            parameters={"type": "object", "properties": {}},
            execution_mode="deferred",
        )
        async def deferred_tool(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="queued", status="success")

        schemas = reg.get_openai_schemas()
        names = {s["function"]["name"] for s in schemas}
        # Both appear by default
        assert names == {"inline_tool", "deferred_tool"}

    @pytest.mark.asyncio
    async def test_registry_execute_inline(self):
        reg = ToolRegistry()

        @reg.register(
            name="add",
            description="Add two numbers",
            parameters={
                "type": "object",
                "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            },
        )
        async def add(*, a: int, b: int, ctx: ToolContext) -> ToolResult:
            return ToolResult(content=str(a + b), status="success")

        ctx = ToolContext()
        result = await reg.execute("add", {"a": 2, "b": 3}, ctx)
        assert result.status == "success"
        assert result.content == "5"

    @pytest.mark.asyncio
    async def test_registry_execute_unknown_tool(self):
        reg = ToolRegistry()
        ctx = ToolContext()
        result = await reg.execute("nonexistent", {}, ctx)
        assert result.status == "error"
        assert "Unknown tool" in result.content

    @pytest.mark.asyncio
    async def test_registry_execute_has_no_time_limit(self):
        """A slow tool is waited for, not cut off (#13)."""
        reg = ToolRegistry()

        @reg.register(
            name="slow",
            description="Slow tool",
            parameters={"type": "object", "properties": {}},
        )
        async def slow(*, ctx: ToolContext) -> ToolResult:
            await asyncio.sleep(0.2)
            return ToolResult(content="done", status="success")

        result = await reg.execute("slow", {}, ToolContext())
        assert result.status == "success"
        assert result.content == "done"

    @pytest.mark.asyncio
    async def test_registry_execute_catches_exceptions(self):
        reg = ToolRegistry()

        @reg.register(
            name="broken",
            description="Always breaks",
            parameters={"type": "object", "properties": {}},
        )
        async def broken(*, ctx: ToolContext) -> ToolResult:
            raise RuntimeError("kaboom")

        ctx = ToolContext()
        result = await reg.execute("broken", {}, ctx)
        assert result.status == "error"
        # The model can repeat a tool result in a channel reply: only the
        # error type goes back to it (#142).
        assert "RuntimeError" in result.content
        assert "kaboom" not in result.content


# ===================================================================
# Part 3 — AgentLoop tests
# ===================================================================


def _build_registry_with_echo() -> ToolRegistry:
    """Create a registry with a simple echo tool for testing the loop."""
    reg = ToolRegistry()

    @reg.register(
        name="echo",
        description="Echoes input",
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
    async def echo(*, text: str, ctx: ToolContext) -> ToolResult:
        return ToolResult(content=f"echo: {text}", status="success")

    return reg


class TestAgentLoop:
    @pytest.mark.asyncio
    async def test_agent_loop_no_tools(self):
        """LLM returns text with no tool calls -> immediate return."""
        reg = ToolRegistry()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            return_value=_make_litellm_response(content="Hello!")
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "Hi"}], model="gpt-4"
        )

        assert result.text == "Hello!"
        assert result.iterations == 0
        assert result.hit_limit is False
        assert result.tool_calls_made == []
        assert result.deferred_actions == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status,metadata,expected", [
        ("success", {"public_repo_read": True}, True),
        ("success", {"public_repo_read": False}, False),
        ("success", None, False),
        ("error", {"public_repo_read": True}, False),
    ])
    async def test_agent_loop_records_a_public_repo_read(self, status, metadata, expected):
        """The handler's mark reaches the audit record, for a success only."""
        reg = ToolRegistry()

        @reg.register(name="search_codebase", description="d",
                      parameters={"type": "object", "properties": {}})
        async def search(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="x", status=status, metadata=metadata)

        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _make_litellm_response(
                tool_calls=[_make_tool_call("search_codebase", {}, "call_1")],
                finish_reason="tool_calls",
            ),
            _make_litellm_response(content="done"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "q"}], model="gpt-4"
        )
        assert result.tool_calls_made[0].public_repo_read is expected

    @pytest.mark.asyncio
    async def test_agent_loop_single_tool_round(self):
        """LLM calls one tool, gets result, then returns text."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()

        # First call: LLM asks to invoke echo tool
        # Second call: LLM returns final text
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="The echo said: hi"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "echo hi"}], model="gpt-4"
        )

        assert result.text == "The echo said: hi"
        assert result.iterations == 1
        assert result.hit_limit is False
        assert len(result.tool_calls_made) == 1
        assert result.tool_calls_made[0].name == "echo"
        assert result.tool_calls_made[0].result_status == "success"

    @pytest.mark.asyncio
    async def test_agent_loop_deferred_action(self):
        """Deferred actions are collected but not fed back to LLM."""
        reg = ToolRegistry()
        deferred_payload = {"type": "send_dm", "user_id": 99}

        @reg.register(
            name="queue_dm",
            description="Queue a DM",
            parameters={"type": "object", "properties": {}},
            execution_mode="deferred",
        )
        async def queue_dm(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(
                content="DM queued", status="success", deferred_action=deferred_payload
            )

        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("queue_dm", {}, "call_d1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="Done"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "send dm"}], model="gpt-4"
        )

        assert len(result.deferred_actions) == 1
        assert result.deferred_actions[0] == deferred_payload

    @pytest.mark.asyncio
    async def test_agent_loop_max_iterations(self):
        """Loop stops when max_iterations is reached and sets hit_limit=True."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()

        # LLM always calls a tool (never returns pure text) with changing args
        # so the repeated-round brake does not trigger before max_iterations.
        call_count = 0

        async def fake_completion(**kwargs):
            nonlocal call_count
            call_count += 1
            return _make_litellm_response(
                content="still thinking",
                tool_calls=[_make_tool_call("echo", {"text": f"loop-{call_count}"}, f"call_loop_{call_count}")],
                finish_reason="tool_calls",
            )

        mock_llm.acompletion = AsyncMock(side_effect=fake_completion)

        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=3)
        result = await loop.run(
            messages=[{"role": "user", "content": "loop"}], model="gpt-4"
        )

        assert result.hit_limit is True
        assert result.iterations == 3
        assert len(result.tool_calls_made) == 3
        assert result.text == "still thinking"

    @pytest.mark.asyncio
    async def test_agent_loop_stops_repeated_identical_tool_rounds(self):
        """Loop brakes when the model repeats the exact same tool round consecutively."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        repeated_call = _make_tool_call("echo", {"text": "loop"}, "call_loop")
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="still thinking",
                    tool_calls=[repeated_call],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(
                    content="still thinking",
                    tool_calls=[repeated_call],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="answer from the results"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=5)
        result = await loop.run(
            messages=[{"role": "user", "content": "loop"}], model="gpt-4"
        )

        assert result.hit_limit is True
        assert result.iterations == 2
        assert len(result.tool_calls_made) == 2
        # The third call is the tool-free final answer.
        assert result.text == "answer from the results"
        assert mock_llm.acompletion.await_count == 3
        assert mock_llm.acompletion.await_args_list[2].kwargs["tool_choice"] == "none"

    @pytest.mark.asyncio
    async def test_agent_loop_has_no_time_limit(self):
        """Slow rounds run to the model's own answer; nothing cuts them off (#13)."""
        reg = ToolRegistry()

        @reg.register(
            name="slow_tool",
            description="Slow",
            parameters={"type": "object", "properties": {"n": {"type": "integer"}}},
        )
        async def slow_tool(*, n: int, ctx: ToolContext) -> ToolResult:
            await asyncio.sleep(0.05)
            return ToolResult(content="done", status="success")

        mock_llm = MagicMock()
        call_count = 0

        async def fake_completion(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count <= 4:
                return _make_litellm_response(
                    content="",
                    tool_calls=[_make_tool_call("slow_tool", {"n": call_count}, f"call_{call_count}")],
                    finish_reason="tool_calls",
                )
            return _make_litellm_response(content="finally done")

        mock_llm.acompletion = AsyncMock(side_effect=fake_completion)

        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=100)
        result = await loop.run(
            messages=[{"role": "user", "content": "go"}], model="gpt-4"
        )

        assert result.hit_limit is False
        assert result.limit_reason is None
        assert result.iterations == 4
        assert [r.result_status for r in result.tool_calls_made] == ["success"] * 4
        assert result.text == "finally done"

    @pytest.mark.asyncio
    async def test_agent_loop_takes_no_time_limit_arguments(self):
        with pytest.raises(TypeError):
            AgentLoop(registry=ToolRegistry(), litellm_client=MagicMock(), timeout_seconds=60)
        with pytest.raises(TypeError):
            AgentLoop(registry=ToolRegistry(), litellm_client=MagicMock(), tool_call_timeout=30)

    @pytest.mark.asyncio
    async def test_iteration_cap_answers_from_gathered_results(self):
        """Tool-only rounds up to the cap end in one tool-free call whose text
        is the reply, not a canned sentence (#13)."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        seen = []

        async def fake_completion(**kwargs):
            seen.append(kwargs)
            if kwargs.get("tool_choice") == "none":
                return _make_litellm_response(content="Here is what I found.")
            return _make_litellm_response(
                content="",
                tool_calls=[_make_tool_call("echo", {"text": str(len(seen))}, f"c{len(seen)}")],
                finish_reason="tool_calls",
            )

        mock_llm.acompletion = AsyncMock(side_effect=fake_completion)
        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=2)
        messages = [{"role": "user", "content": "go"}]
        result = await loop.run(messages=messages, model="gpt-4")

        assert result.hit_limit is True
        assert result.limit_reason == "iterations"
        assert result.text == "Here is what I found."
        assert len(seen) == 3
        final = seen[-1]
        assert final["tool_choice"] == "none"
        assert final["tools"]  # schemas stay: the history holds tool messages
        assert final["messages"][-1]["role"] == "user"
        assert "no more tool calls" in final["messages"][-1]["content"]
        # The note is for that one call only; it is not left in the history.
        assert messages[-1]["role"] == "tool"

    @pytest.mark.asyncio
    async def test_final_answer_failure_falls_back_to_canned_text(self):
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()

        async def fake_completion(**kwargs):
            if kwargs.get("tool_choice") == "none":
                raise RuntimeError("provider down")
            return _make_litellm_response(
                content="",
                tool_calls=[_make_tool_call("echo", {"text": "x"}, "c1")],
                finish_reason="tool_calls",
            )

        mock_llm.acompletion = AsyncMock(side_effect=fake_completion)
        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=1)
        result = await loop.run(messages=[{"role": "user", "content": "go"}], model="gpt-4")

        assert result.hit_limit is True
        assert result.text == "I reached the maximum number of tool iterations."

    @pytest.mark.asyncio
    async def test_repeat_brake_answers_from_gathered_results(self):
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()

        async def fake_completion(**kwargs):
            if kwargs.get("tool_choice") == "none":
                return _make_litellm_response(content="Answer from results.")
            return _make_litellm_response(
                content="Let me search.",
                tool_calls=[_make_tool_call("echo", {"text": "same"}, "c1")],
                finish_reason="tool_calls",
            )

        mock_llm.acompletion = AsyncMock(side_effect=fake_completion)
        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=10)
        result = await loop.run(messages=[{"role": "user", "content": "go"}], model="gpt-4")

        assert result.hit_limit is True
        assert result.limit_reason == "repeat"
        # The preamble is not sent as the answer.
        assert result.text == "Answer from results."

    @pytest.mark.asyncio
    async def test_failed_tool_result_is_marked_for_the_model(self):
        """An error result reaches the model with a failure marker; a good
        result is passed through unchanged (ops #153)."""
        reg = _build_registry_with_echo()

        @reg.register(
            name="broken",
            description="Always fails",
            parameters={"type": "object", "properties": {}},
        )
        async def broken(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="Access denied to repo X", status="error")

        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="",
                    tool_calls=[
                        _make_tool_call("broken", {}, "c1"),
                        _make_tool_call("echo", {"text": "hi"}, "c2"),
                    ],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="done"),
            ]
        )
        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        messages = [{"role": "user", "content": "go"}]
        await loop.run(messages=messages, model="gpt-4")

        tool_msgs = {m["name"]: m["content"] for m in messages if m.get("role") == "tool"}
        assert tool_msgs["broken"] == "[TOOL FAILED: broken] Access denied to repo X"
        assert tool_msgs["echo"] == "echo: hi"

    @pytest.mark.asyncio
    async def test_agent_loop_callbacks(self):
        """on_tool_start and on_tool_end callbacks are invoked."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("echo", {"text": "cb"}, "call_cb")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="ok"),
            ]
        )

        on_start = AsyncMock()
        on_end = AsyncMock()

        loop = AgentLoop(
            registry=reg,
            litellm_client=mock_llm,
            on_tool_start=on_start,
            on_tool_end=on_end,
        )
        await loop.run(
            messages=[{"role": "user", "content": "test"}], model="gpt-4"
        )

        on_start.assert_awaited_once_with("echo", {"text": "cb"})
        on_end.assert_awaited_once()
        end_call_args = on_end.call_args
        assert end_call_args[0][0] == "echo"
        assert end_call_args[0][1] == {"text": "cb"}
        assert isinstance(end_call_args[0][2], ToolResult)
        assert end_call_args[0][2].status == "success"

    @pytest.mark.asyncio
    async def test_callbacks_show_only_registered_names_and_declared_keys(self):
        """The model writes tool names and argument keys, so the progress
        callbacks get only what the registry knows (ops #194)."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[
                        _make_tool_call("echo", {"text": "cb", "SECRETKEY1234": "x"}, "c1"),
                        _make_tool_call("SECRETNAME1234", {"k": "v"}, "c2"),
                    ],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="ok"),
            ]
        )
        on_start = AsyncMock()
        on_end = AsyncMock()
        reg.execute = AsyncMock(wraps=reg.execute)
        loop = AgentLoop(registry=reg, litellm_client=mock_llm,
                         on_tool_start=on_start, on_tool_end=on_end)
        await loop.run(messages=[{"role": "user", "content": "test"}], model="gpt-4")

        # The real calls still get the model's name and every argument.
        assert [c.args[:2] for c in reg.execute.await_args_list] == [
            ("echo", {"text": "cb", "SECRETKEY1234": "x"}), ("SECRETNAME1234", {"k": "v"})]

        assert [c.args for c in on_start.await_args_list] == [
            ("echo", {"text": "cb"}), ("unknown_tool", {})]
        assert [c.args[:2] for c in on_end.await_args_list] == [
            ("echo", {"text": "cb"}), ("unknown_tool", {})]

    @pytest.mark.asyncio
    async def test_agent_loop_tool_error_continues(self):
        """When a tool returns an error, the error is fed back to LLM and loop continues."""
        reg = ToolRegistry()

        @reg.register(
            name="fail_tool",
            description="Always fails",
            parameters={"type": "object", "properties": {}},
        )
        async def fail_tool(*, ctx: ToolContext) -> ToolResult:
            return ToolResult(content="something went wrong", status="error")

        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                # LLM calls the failing tool
                _make_litellm_response(
                    tool_calls=[_make_tool_call("fail_tool", {}, "call_f1")],
                    finish_reason="tool_calls",
                ),
                # LLM sees the error and responds with text
                _make_litellm_response(content="Sorry, that tool failed."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "try it"}], model="gpt-4"
        )

        assert result.text == "Sorry, that tool failed."
        assert result.iterations == 1
        assert result.tool_calls_made[0].result_status == "error"
        assert result.hit_limit is False

        # Verify the error content was appended to messages for the LLM
        # The second acompletion call should have received the tool error message
        second_call_messages = mock_llm.acompletion.call_args_list[1]
        msgs = second_call_messages.kwargs.get("messages") or second_call_messages[1].get("messages", [])
        tool_msg = [m for m in msgs if m.get("role") == "tool"]
        assert len(tool_msg) == 1
        assert "something went wrong" in tool_msg[0]["content"]


# ===================================================================
# Part 4 — Pipeline registry & migrated tool tests
# ===================================================================


class TestPipelineRegistry:
    """Tests for get_pipeline_registry() and the 5 migrated tools."""

    def test_default_registry_has_migrated_tools(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        expected = {
            "web_search",
            "search_channel_messages",
            "create_file",
            "read_attachment_content",
            "create_report",
            # Support Bot Modernization tools
            "search_thread_messages",
            "search_support_history",
            "update_thread_status",
            # Repository tools (authorization bound to ToolContext)
            "fetch_github_repo",
            "get_file_content",
            "search_codebase",
            "list_symbols",
        }
        assert set(reg.tools.keys()) == expected

    def test_default_registry_schemas_are_openai_format(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        schemas = reg.get_openai_schemas()
        for schema in schemas:
            assert schema["type"] == "function"
            assert "name" in schema["function"]
            assert "description" in schema["function"]
            assert "parameters" in schema["function"]

    def test_legacy_tools_still_available(self):
        from app.tools import get_available_tools

        tools = get_available_tools()
        names = {t["function"]["name"] for t in tools}
        assert "fetch_github_repo" in names
        assert "get_file_content" in names
        assert "search_codebase" in names
        assert "list_symbols" in names
        # These should NOT be in legacy tools anymore
        assert "create_file" not in names
        assert "create_report" not in names
        assert "search_channel_messages" not in names
        assert "read_attachment_content" not in names


class TestWebSearchTool:
    """Tests for the web_search pipeline tool."""

    @pytest.mark.asyncio
    async def test_web_search_tool_schema(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        assert "web_search" in reg.tools
        schema = [
            s
            for s in reg.get_openai_schemas()
            if s["function"]["name"] == "web_search"
        ][0]
        assert "query" in schema["function"]["parameters"]["properties"]

    @pytest.mark.asyncio
    async def test_web_search_tool_no_api_key(self, monkeypatch):
        monkeypatch.delenv("SERPER_API_KEY", raising=False)
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()
        result = await reg.execute("web_search", {"query": "test"}, ctx)
        assert result.status == "error"


class TestCreateFileTool:
    """Tests for the create_file pipeline tool."""

    @pytest.mark.asyncio
    async def test_create_file_tool_returns_deferred(self):
        from app.tools import FileGenerationRequest, get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()
        result = await reg.execute(
            "create_file",
            {"filename": "test.py", "content": "print('hi')", "description": "test"},
            ctx,
        )
        assert result.status == "success"
        assert isinstance(result.deferred_action, FileGenerationRequest)


class TestCreateReportTool:
    """Tests for the create_report pipeline tool."""

    @pytest.mark.asyncio
    async def test_create_report_tool_returns_deferred(self):
        from app.tools import ReportCreationRequest, get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()
        result = await reg.execute(
            "create_report",
            {
                "project": "Test",
                "category": "error",
                "title": "Bug",
                "details": "broken",
            },
            ctx,
        )
        assert result.status == "success"
        assert isinstance(result.deferred_action, ReportCreationRequest)

    @pytest.mark.asyncio
    async def test_create_report_invalid_category_defaults_to_suggestion(self):
        from app.tools import ReportCreationRequest, get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()
        result = await reg.execute(
            "create_report",
            {
                "project": "Test",
                "category": "invalid_cat",
                "title": "Misc",
                "details": "some details",
            },
            ctx,
        )
        assert result.status == "success"
        assert isinstance(result.deferred_action, ReportCreationRequest)
        assert result.deferred_action.category == "suggestion"

    @pytest.mark.asyncio
    async def test_create_report_truncates_title_and_details(self):
        from app.tools import ReportCreationRequest, get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()
        long_title = "A" * 300
        long_details = "B" * 5000
        result = await reg.execute(
            "create_report",
            {
                "project": "Test",
                "category": "error",
                "title": long_title,
                "details": long_details,
            },
            ctx,
        )
        assert result.status == "success"
        assert len(result.deferred_action.title) <= 200
        assert len(result.deferred_action.details) <= 3000


class TestReadAttachmentTool:
    """Tests for the read_attachment_content pipeline tool."""

    @pytest.mark.asyncio
    async def test_read_attachment_tool(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext(attachment_cache={"test.txt": "Hello world"})
        result = await reg.execute(
            "read_attachment_content", {"filename": "test.txt"}, ctx
        )
        assert result.status == "success"
        assert "Hello world" in result.content

    @pytest.mark.asyncio
    async def test_read_attachment_not_found(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext(attachment_cache={})
        result = await reg.execute(
            "read_attachment_content", {"filename": "missing.txt"}, ctx
        )
        assert result.status == "error"

    @pytest.mark.asyncio
    async def test_read_attachment_no_cache(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()  # attachment_cache is None
        result = await reg.execute(
            "read_attachment_content", {"filename": "missing.txt"}, ctx
        )
        assert result.status == "error"


def _text_pdf(*texts: str) -> bytes:
    """A minimal PDF with one page per text, each page drawing its text."""
    n = len(texts)
    font_id = 3 + 2 * n
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
    ]
    for i, text in enumerate(texts):
        stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {4 + 2 * i} 0 R >>".encode()
        )
        objs.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
        )
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class TestReadAttachmentFromModuleCache:
    """Production passes attachment_cache=None; the tool must read the
    per-channel module cache that the preview filled (ops #136)."""

    @pytest.fixture(autouse=True)
    def _clean_cache(self):
        import app.tools as tools
        tools._attachment_cache.clear()
        yield
        tools._attachment_cache.clear()

    async def _read(self, args, channel_id=111):
        from app.tools import get_pipeline_registry
        ctx = ToolContext(channel_id=channel_id, attachment_cache=None)
        return await get_pipeline_registry().execute("read_attachment_content", args, ctx)

    @pytest.mark.asyncio
    async def test_reads_text_cached_for_the_channel(self):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"alpha\nbeta\ngamma", "text/plain")
        result = await self._read({"filename": "notes.txt"})
        assert result.status == "success"
        assert "alpha" in result.content and "gamma" in result.content

    @pytest.mark.asyncio
    async def test_line_range(self):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"alpha\nbeta\ngamma", "text/plain")
        result = await self._read({"filename": "notes.txt", "start_line": 2, "end_line": 2})
        assert result.status == "success"
        assert "beta" in result.content
        assert "alpha" not in result.content and "gamma" not in result.content
        assert "lines 2-2 of 3" in result.content

    @pytest.mark.asyncio
    async def test_reads_a_docx(self):
        import io
        import zipfile
        from app.tools import cache_attachment
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Hello docx</w:t></w:r></w:p></w:body></w:document>",
            )
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        cache_attachment(111, "a.docx", buf.getvalue(), mime)
        result = await self._read({"filename": "a.docx"})
        assert result.status == "success"
        assert "Hello docx" in result.content

    @pytest.mark.asyncio
    async def test_unreadable_docx_asks_for_another_copy(self):
        from app.tools import cache_attachment
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        cache_attachment(111, "broken.docx", b"not a zip", mime)
        result = await self._read({"filename": "broken.docx"})
        assert result.status == "error"
        assert "cannot be read" in result.content
        assert "different copy" in result.content

    @pytest.mark.asyncio
    async def test_long_file_is_cut_and_points_at_line_range(self):
        from app.tools import ATTACHMENT_READ_MAX_CHARS, cache_attachment
        line = "x" * 99 + "\n"
        data = (line * (ATTACHMENT_READ_MAX_CHARS // 100 + 50)).encode()
        cache_attachment(111, "big.txt", data, "text/plain")
        result = await self._read({"filename": "big.txt"})
        assert result.status == "success"
        assert len(result.content) < ATTACHMENT_READ_MAX_CHARS + 500
        assert "start_line" in result.content

    @pytest.mark.asyncio
    async def test_cut_pointer_uses_file_line_numbers_inside_a_range(self):
        from app.tools import ATTACHMENT_READ_MAX_CHARS, cache_attachment
        line = "y" * 99 + "\n"
        n = 3 * (ATTACHMENT_READ_MAX_CHARS // 100)
        cache_attachment(111, "big.txt", (line * n).encode(), "text/plain")
        result = await self._read({"filename": "big.txt", "start_line": 1000})
        assert result.status == "success"
        # About 600 lines fit; the pointer must continue past line 1000.
        import re as _re
        m = _re.search(r"start_line=(\d+)", result.content)
        assert m and int(m.group(1)) > 1000
        assert f"of {n + 1}" in result.content

    @pytest.mark.asyncio
    async def test_inverted_range_is_an_error(self):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"a\nb\nc\nd\ne", "text/plain")
        result = await self._read({"filename": "notes.txt", "start_line": 5, "end_line": 3})
        assert result.status == "error"
        assert "end_line" in result.content

    @pytest.mark.asyncio
    async def test_content_with_backticks_gets_a_longer_fence(self):
        from app.tools import cache_attachment
        cache_attachment(111, "doc.md", b"before\n```\ncode\n```\nafter", "text/markdown")
        result = await self._read({"filename": "doc.md"})
        assert result.status == "success"
        assert "\n````\n" in result.content

    @pytest.mark.asyncio
    async def test_pdf_text_is_extracted_not_sent_as_bytes(self):
        from app.tools import cache_attachment
        cache_attachment(111, "a.pdf", _text_pdf("Hello PDF"), "application/pdf")
        result = await self._read({"filename": "a.pdf"})
        assert result.status == "success"
        assert "Hello PDF" in result.content
        assert "%PDF" not in result.content

    @pytest.mark.asyncio
    async def test_pdf_without_text_layer_is_an_error(self):
        import io
        from pypdf import PdfWriter
        from app.tools import cache_attachment
        w = PdfWriter()
        w.add_blank_page(width=200, height=200)
        buf = io.BytesIO()
        w.write(buf)
        cache_attachment(111, "scan.pdf", buf.getvalue(), "application/pdf")
        result = await self._read({"filename": "scan.pdf"})
        assert result.status == "error"
        assert "no text layer" in result.content
        assert "%PDF" not in result.content

    @pytest.mark.asyncio
    async def test_broken_pdf_is_an_error(self):
        from app.tools import cache_attachment
        cache_attachment(111, "bad.pdf", b"%PDF-1.7\n\x00\x9c garbage", "application/pdf")
        result = await self._read({"filename": "bad.pdf"})
        assert result.status == "error"
        assert "\x9c" not in result.content

    @pytest.mark.asyncio
    async def test_binary_of_unknown_type_is_refused(self):
        from app.tools import cache_attachment
        cache_attachment(111, "blob.bin", b"\x89PNG\x00\x01\xff\xfe", "application/octet-stream")
        result = await self._read({"filename": "blob.bin"})
        assert result.status == "error"
        assert "binary" in result.content

    @pytest.mark.asyncio
    async def test_utf8_source_of_unknown_type_is_read(self):
        from app.tools import cache_attachment
        cache_attachment(111, "main.rs", b"fn main() {}", "application/octet-stream")
        result = await self._read({"filename": "main.rs"})
        assert result.status == "success"
        assert "fn main()" in result.content

    @pytest.mark.asyncio
    async def test_reads_an_odt(self):
        import io
        import zipfile
        from app.tools import cache_attachment
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "content.xml",
                '<office:document-content '
                'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
                "<office:body><office:text><text:p>Hello odt</text:p>"
                "</office:text></office:body></office:document-content>",
            )
        cache_attachment(111, "a.odt", buf.getvalue(), "application/vnd.oasis.opendocument.text")
        result = await self._read({"filename": "a.odt"})
        assert result.status == "success"
        assert "Hello odt" in result.content

    @pytest.mark.asyncio
    async def test_legacy_execute_tool_uses_the_same_reader(self):
        from app.tools import ToolExecutionError, cache_attachment, execute_tool
        cache_attachment(111, "notes.txt", b"one\ntwo", "text/plain")
        out = await execute_tool(
            "read_attachment_content", {"filename": "notes.txt", "start_line": 2}, channel_id=111
        )
        assert "two" in out and "one" not in out
        cache_attachment(111, "blob.bin", b"\x00\xff", "application/octet-stream")
        with pytest.raises(ToolExecutionError):
            await execute_tool("read_attachment_content", {"filename": "blob.bin"}, channel_id=111)

    @pytest.mark.asyncio
    async def test_long_pdf_is_extracted_only_as_far_as_needed(self, monkeypatch):
        import app.tools as tools
        monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 40)
        pdf = _text_pdf(*(f"Page text number {i}" for i in range(1, 11)))
        tools.cache_attachment(111, "long.pdf", pdf, "application/pdf")
        result = await self._read({"filename": "long.pdf"})
        assert result.status == "success"
        assert "Page text number 1" in result.content
        assert "Page text number 10" not in result.content
        assert "of 10" in result.content  # says the PDF was read only partly
        # A later range reads further into the PDF.
        later = await self._read({"filename": "long.pdf", "start_line": 28, "end_line": 29})
        assert later.status == "success"
        assert "Page text number 10" in later.content

    @pytest.mark.asyncio
    async def test_start_line_past_the_end_is_an_error(self):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"a\nb\nc", "text/plain")
        result = await self._read({"filename": "notes.txt", "start_line": 10})
        assert result.status == "error"
        assert "3 lines" in result.content

    @pytest.mark.asyncio
    async def test_mime_type_with_parameters_is_text(self):
        from app.tools import cache_attachment
        cache_attachment(111, "l1.txt", "caf\xe9".encode("latin-1"), "text/plain; charset=latin-1")
        result = await self._read({"filename": "l1.txt"})
        assert result.status == "success"
        assert "caf\xe9" in result.content

    @pytest.mark.asyncio
    async def test_cache_lookup_runs_on_the_event_loop(self, monkeypatch):
        import threading
        import app.tools as tools
        loop_thread = threading.get_ident()
        seen = []
        real = tools._cache_entry_visible

        def spy(*a, **k):
            seen.append(threading.get_ident())
            return real(*a, **k)

        monkeypatch.setattr(tools, "_cache_entry_visible", spy)
        tools.cache_attachment(111, "notes.txt", b"x", "text/plain")
        result = await self._read({"filename": "notes.txt"})
        assert result.status == "success"
        # Looked up before extraction and again after it (PR 108 review),
        # both times on the event loop.
        assert seen and set(seen) == {loop_thread}

    @pytest.mark.asyncio
    async def test_single_long_line_can_be_read_to_the_end(self, monkeypatch):
        import re as _re
        import app.tools as tools
        monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 10)
        tools.cache_attachment(111, "min.json", b"0123456789abcdefghijXYZ", "application/json")
        first = await self._read({"filename": "min.json"})
        assert first.status == "success" and "0123456789" in first.content
        m = _re.search(r"start_line=(\d+) and start_char=(\d+)", first.content)
        assert m and m.groups() == ("1", "10")
        second = await self._read({"filename": "min.json", "start_line": 1, "start_char": 10})
        assert "abcdefghij" in second.content and "0123456789" not in second.content
        m = _re.search(r"start_char=(\d+)", second.content)
        assert m and m.group(1) == "20"
        third = await self._read({"filename": "min.json", "start_line": 1, "start_char": 20})
        assert third.status == "success" and "XYZ" in third.content
        assert "cut at" not in third.content

    @pytest.mark.asyncio
    async def test_cut_at_the_end_of_a_line_resumes_at_the_next(self, monkeypatch):
        import re as _re
        import app.tools as tools
        monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 10)
        tools.cache_attachment(111, "t.txt", b"0123456789abcdefghij\nnext", "text/plain")
        second = await self._read({"filename": "t.txt", "start_line": 1, "start_char": 10})
        assert "abcdefghij" in second.content
        m = _re.search(r"Continue with start_line=(\d+)([^.\]]*)", second.content)
        assert m and m.group(1) == "2" and "start_char" not in m.group(2)
        third = await self._read({"filename": "t.txt", "start_line": 2})
        assert third.status == "success" and "next" in third.content

    @pytest.mark.asyncio
    async def test_start_char_past_the_line_is_an_error(self):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"abc\ndef", "text/plain")
        result = await self._read({"filename": "notes.txt", "start_line": 1, "start_char": 3})
        assert result.status == "error"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("args", [
        {"start_line": 0}, {"start_line": -1}, {"end_line": -1}, {"end_line": 0},
    ])
    async def test_nonpositive_bounds_are_errors(self, args):
        from app.tools import cache_attachment
        cache_attachment(111, "notes.txt", b"a\nb\nc", "text/plain")
        result = await self._read({"filename": "notes.txt", **args})
        assert result.status == "error"
        assert "1 or more" in result.content

    @pytest.mark.asyncio
    async def test_explicit_pdf_range_stops_at_the_character_budget(self, monkeypatch):
        import app.tools as tools
        monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 40)
        pdf = _text_pdf(*(f"Page text number {i}" for i in range(1, 11)))
        tools.cache_attachment(111, "long.pdf", pdf, "application/pdf")
        result = await self._read({"filename": "long.pdf", "start_line": 1, "end_line": 10000})
        assert result.status == "success"
        assert "of 10" in result.content  # extraction stopped early
        assert "Page text number 10" not in result.content

    @pytest.mark.asyncio
    async def test_pdf_with_blank_first_page_and_short_range_finds_text(self):
        from app.tools import cache_attachment
        cache_attachment(111, "b.pdf", _text_pdf(" ", "Second page text", "Third"), "application/pdf")
        result = await self._read({"filename": "b.pdf", "start_line": 1, "end_line": 1})
        assert result.status == "success"
        assert "no text layer" not in result.content
        assert "Page 2" in result.content

    @pytest.mark.asyncio
    async def test_other_channels_files_are_not_visible(self):
        from app.tools import cache_attachment
        cache_attachment(222, "secret.txt", b"other channel", "text/plain")
        result = await self._read({"filename": "secret.txt"}, channel_id=111)
        assert result.status == "error"
        assert "other channel" not in result.content

    @pytest.mark.asyncio
    async def test_missing_file_lists_this_channels_files(self):
        from app.tools import cache_attachment
        cache_attachment(111, "here.txt", b"x", "text/plain")
        result = await self._read({"filename": "gone.txt"})
        assert result.status == "error"
        assert "here.txt" in result.content


class TestSearchChannelMessagesTool:
    """Tests for the search_channel_messages pipeline tool."""

    @pytest.mark.asyncio
    async def test_search_channel_messages_schema(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        assert "search_channel_messages" in reg.tools
        schema = [
            s
            for s in reg.get_openai_schemas()
            if s["function"]["name"] == "search_channel_messages"
        ][0]
        assert "query" in schema["function"]["parameters"]["properties"]

    @pytest.mark.asyncio
    async def test_search_channel_messages_no_discord_channel(self):
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        ctx = ToolContext()  # no discord_channel
        result = await reg.execute(
            "search_channel_messages", {"query": "hello"}, ctx
        )
        assert result.status == "error"

    @pytest.mark.asyncio
    async def test_search_channel_messages_returns_results(self):
        """Test with a mock discord channel that yields messages."""
        from datetime import datetime, timezone

        from app.tools import get_pipeline_registry

        # Build mock messages
        mock_msg1 = MagicMock()
        mock_msg1.author.bot = False
        mock_msg1.author.display_name = "Alice"
        mock_msg1.content = "hello world from alice"
        mock_msg1.created_at = datetime(2026, 1, 15, 10, 30, tzinfo=timezone.utc)

        mock_msg2 = MagicMock()
        mock_msg2.author.bot = True  # bot message, should be skipped
        mock_msg2.content = "bot message"
        mock_msg2.created_at = datetime(2026, 1, 15, 10, 31, tzinfo=timezone.utc)

        mock_msg3 = MagicMock()
        mock_msg3.author.bot = False
        mock_msg3.author.display_name = "Bob"
        mock_msg3.content = "no match here"
        mock_msg3.created_at = datetime(2026, 1, 15, 10, 32, tzinfo=timezone.utc)

        # Build an async iterator for channel.history()
        async def mock_history(limit=200):
            for msg in [mock_msg1, mock_msg2, mock_msg3]:
                yield msg

        mock_channel = MagicMock()
        mock_channel.history = mock_history

        reg = get_pipeline_registry()
        ctx = ToolContext(discord_channel=mock_channel)
        result = await reg.execute(
            "search_channel_messages", {"query": "hello"}, ctx
        )
        assert result.status == "success"
        assert "Alice" in result.content
        assert "hello world" in result.content
        # Bob's message should not be included (no keyword match)
        assert "Bob" not in result.content


# ===================================================================
# Part 6 — End-to-end integration test
# ===================================================================


class TestEndToEnd:
    @pytest.mark.asyncio
    async def test_full_pipeline_web_search_then_respond(self):
        """Full pipeline: LLM calls web_search, gets error (no key), responds."""
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="Let me search for that.",
                    tool_calls=[
                        _make_tool_call("web_search", {"query": "python 3.13 release"})
                    ],
                ),
                _make_litellm_response(
                    content="Python 3.13 was released in October 2024."
                ),
            ]
        )

        loop = AgentLoop(
            registry=reg,
            litellm_client=mock_llm,
            max_iterations=5,
        )

        result = await loop.run(
            messages=[{"role": "user", "content": "When was Python 3.13 released?"}],
            model="test-model",
            tool_context=ToolContext(),
        )

        assert result.text == "Python 3.13 was released in October 2024."
        assert result.iterations == 1
        assert len(result.tool_calls_made) == 1
        assert result.tool_calls_made[0].name == "web_search"
        assert mock_llm.acompletion.call_count == 2

    @pytest.mark.asyncio
    async def test_pipeline_deferred_file_then_report(self):
        """LLM creates a file and a report in one loop, both deferred."""
        from app.tools import get_pipeline_registry

        reg = get_pipeline_registry()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="Creating file and report.",
                    tool_calls=[
                        _make_tool_call("create_file", {
                            "filename": "test.py",
                            "content": "print('hi')",
                            "description": "test",
                        }, call_id="call_file"),
                        _make_tool_call("create_report", {
                            "project": "Test",
                            "category": "error",
                            "title": "Bug found",
                            "details": "Something is broken",
                        }, call_id="call_report"),
                    ],
                ),
                _make_litellm_response(content="Done! File created and report filed."),
            ]
        )

        loop = AgentLoop(
            registry=reg,
            litellm_client=mock_llm,
            max_iterations=5,
        )

        result = await loop.run(
            messages=[{"role": "user", "content": "Make a file and report a bug"}],
            model="test-model",
            tool_context=ToolContext(),
        )

        assert result.text == "Done! File created and report filed."
        assert len(result.deferred_actions) == 2
        assert result.iterations == 1
        assert len(result.tool_calls_made) == 2

    @pytest.mark.asyncio
    async def test_pipeline_multi_round_tool_calls(self):
        """LLM calls tools across multiple rounds before final response."""
        reg = ToolRegistry()

        @reg.register(
            name="step",
            description="Take a step",
            parameters={"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]},
            execution_mode="inline",
        )
        async def step(n: int, *, ctx: ToolContext) -> ToolResult:
            return ToolResult(content=f"Step {n} done", status="success")

        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(content="", tool_calls=[_make_tool_call("step", {"n": 1}, "c1")]),
                _make_litellm_response(content="", tool_calls=[_make_tool_call("step", {"n": 2}, "c2")]),
                _make_litellm_response(content="All 2 steps complete."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=5)
        result = await loop.run(
            messages=[{"role": "user", "content": "do 2 steps"}],
            model="test-model",
            tool_context=ToolContext(),
        )

        assert result.text == "All 2 steps complete."
        assert result.iterations == 2
        assert len(result.tool_calls_made) == 2
        assert mock_llm.acompletion.call_count == 3


class TestAgentLoopEmptyFinalResponse:
    """Regression: gemini-3.5-flash on litellm 1.80.5 returned a zero-token
    final round after a tool call, and the bot went silent with no log trail."""

    @pytest.mark.asyncio
    async def test_empty_final_response_after_tool_round_logs_warning(self, caplog):
        import logging as _logging

        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content=None, finish_reason="stop"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        with caplog.at_level(_logging.WARNING):
            result = await loop.run(
                messages=[{"role": "user", "content": "echo hi"}], model="gemini/gemini-3.5-flash"
            )

        assert result.text == ""
        assert result.iterations == 1
        assert any(
            "empty" in rec.getMessage().lower() and rec.levelno >= _logging.WARNING
            for rec in caplog.records
        ), "AgentLoop must warn when the final LLM response is empty"
        # A plain empty reply ("stop") is not retried.
        assert mock_llm.acompletion.call_count == 2

    @pytest.mark.asyncio
    async def test_length_cut_empty_reply_after_tools_is_retried_with_larger_cap(self):
        """A thinking model spent the whole 800-token cap on hidden reasoning
        after many tool rounds and wrote nothing: ask once more, with a larger
        cap and tools off, and send that answer."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content=None, finish_reason="length"),
                _make_litellm_response(content="Here is the answer."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "echo hi"}],
            model="gemini/gemini-3.5-flash",
            max_tokens=800,
        )

        assert result.text == "Here is the answer."
        assert mock_llm.acompletion.call_count == 3
        retry = mock_llm.acompletion.await_args_list[2].kwargs
        assert retry["max_tokens"] > 800
        assert retry["tool_choice"] == "none"
        assert "no more tool calls" in retry["messages"][-1]["content"]
        # The earlier calls kept the normal cap.
        assert mock_llm.acompletion.await_args_list[1].kwargs["max_tokens"] == 800

    @pytest.mark.asyncio
    async def test_length_retry_runs_even_after_an_earlier_preamble(self):
        """Text sent alongside a tool call ("Let me check...") is not the
        answer: a final round cut off by the cap is still retried."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="Let me check.",
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content="\n", finish_reason="length"),
                _make_litellm_response(content="The real answer."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "echo hi"}],
            model="test-model",
            max_tokens=800,
        )

        assert result.text == "The real answer."
        assert mock_llm.acompletion.call_count == 3

    @pytest.mark.asyncio
    async def test_failed_length_retry_keeps_earlier_preamble_as_fallback(self):
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    content="Let me check.",
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content=None, finish_reason="length"),
                _make_litellm_response(content=None, finish_reason="length"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "echo hi"}],
            model="test-model",
            max_tokens=800,
        )

        assert result.text == "Let me check."
        assert mock_llm.acompletion.call_count == 3

    @pytest.mark.asyncio
    async def test_brake_final_answer_cut_off_by_cap_is_retried_once(self):
        """The iteration brake asks for a final answer; if that is cut off
        before any text it gets the same single retry, not the canned text."""
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(
                    tool_calls=[_make_tool_call("echo", {"text": "hi"}, "call_1")],
                    finish_reason="tool_calls",
                ),
                _make_litellm_response(content=None, finish_reason="length"),
                _make_litellm_response(content="Answer from the results."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm, max_iterations=1)
        result = await loop.run(
            messages=[{"role": "user", "content": "echo hi"}],
            model="test-model",
            max_tokens=800,
        )

        assert result.hit_limit is True
        assert result.text == "Answer from the results."
        calls = mock_llm.acompletion.await_args_list
        assert len(calls) == 3
        assert calls[1].kwargs["max_tokens"] == 800
        assert calls[2].kwargs["max_tokens"] > 800
        assert calls[2].kwargs["tool_choice"] == "none"

    @pytest.mark.asyncio
    async def test_length_cut_empty_reply_without_tools_retries_without_note(self):
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(content="", finish_reason="length"),
                _make_litellm_response(content="Answer."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        messages = [{"role": "user", "content": "hello"}]
        result = await loop.run(messages=messages, model="test-model", max_tokens=800)

        assert result.text == "Answer."
        retry = mock_llm.acompletion.await_args_list[1].kwargs
        assert retry["max_tokens"] >= 4096
        assert retry["messages"][-1] == {"role": "user", "content": "hello"}

    @pytest.mark.asyncio
    async def test_length_retry_uses_max_completion_tokens_when_that_is_the_param(self):
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(content=None, finish_reason="length"),
                _make_litellm_response(content="Answer."),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "hi"}],
            model="test-model",
            max_completion_tokens=800,
        )

        assert result.text == "Answer."
        retry = mock_llm.acompletion.await_args_list[1].kwargs
        assert retry["max_completion_tokens"] > 800
        assert "max_tokens" not in retry

    @pytest.mark.asyncio
    async def test_length_retry_that_is_also_empty_still_warns_once(self, caplog):
        import logging as _logging

        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[
                _make_litellm_response(content=None, finish_reason="length"),
                _make_litellm_response(content=None, finish_reason="length"),
            ]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        with caplog.at_level(_logging.WARNING):
            result = await loop.run(
                messages=[{"role": "user", "content": "hi"}],
                model="test-model",
                max_tokens=800,
            )

        assert result.text == ""
        assert mock_llm.acompletion.call_count == 2  # one retry, no more
        assert any(
            "empty final response" in rec.getMessage() for rec in caplog.records
        )

    @pytest.mark.asyncio
    async def test_length_retry_skipped_when_cap_cannot_grow(self, monkeypatch):
        import app.model_config as model_config

        class _Cfg:
            max_output_tokens = 800

        monkeypatch.setattr(model_config, "get_model_config", lambda m: _Cfg())
        reg = _build_registry_with_echo()
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(
            side_effect=[_make_litellm_response(content=None, finish_reason="length")]
        )

        loop = AgentLoop(registry=reg, litellm_client=mock_llm)
        result = await loop.run(
            messages=[{"role": "user", "content": "hi"}],
            model="tiny-model",
            max_tokens=800,
        )

        assert result.text == ""
        assert mock_llm.acompletion.call_count == 1


# ---- ops #157: a call that failed is not run again in the turn ------------


def _registry_with_failing_tool(results):
    """A registry whose 'flaky' tool returns the given results in order and
    records each call's arguments."""
    reg = _build_registry_with_echo()
    calls = []

    @reg.register(
        name="flaky",
        description="Fails",
        parameters={"type": "object", "properties": {"q": {"type": "object"}}},
    )
    async def flaky(*, ctx: ToolContext, **kwargs) -> ToolResult:
        calls.append(kwargs)
        item = results[min(len(calls), len(results)) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    return reg, calls


def _tool_round(*calls):
    return _make_litellm_response(
        content="working", tool_calls=list(calls), finish_reason="tool_calls"
    )


def _raw_call(name, raw_arguments, call_id):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": raw_arguments}}


class TestRefusedRepeats:
    @pytest.mark.asyncio
    async def test_failed_call_runs_once_then_the_loop_answers(self):
        from app.tool_pipeline import REFUSED_REPEAT_STATUS

        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="permission denied", status="error")]
        )
        call = _make_tool_call("flaky", {"q": {"a": 1}}, "c1")
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(call),
            _tool_round(dict(call, id="c2")),
            _make_litellm_response(content="It failed: permission denied."),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 1
        assert [r.result_status for r in result.tool_calls_made] == [
            "error", REFUSED_REPEAT_STATUS
        ]
        assert result.limit_reason == "repeat" and result.hit_limit
        assert result.text == "It failed: permission denied."
        # The model saw why the second call was not run.
        refused_msg = [m for m in mock_llm.acompletion.call_args_list[-1].kwargs["messages"]
                       if m.get("role") == "tool"][-1]
        assert "already failed" in refused_msg["content"]
        assert "permission denied" in refused_msg["content"]

    @pytest.mark.asyncio
    async def test_same_arguments_in_another_order_and_spacing_are_refused(self):
        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="nope", status="error")]
        )
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(_raw_call("flaky", '{"q": {"a": 1, "b": 2}}', "c1")),
            _tool_round(_raw_call("flaky", '{ "q":{"b":2,"a":1} }', "c2")),
            _make_litellm_response(content="done"),
        ])
        await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_fail_other_call_same_failing_call_is_refused(self):
        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="nope", status="error")]
        )
        failing = _make_tool_call("flaky", {"q": {"x": 1}}, "c1")
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(failing),
            _tool_round(_make_tool_call("echo", {"text": "hi"}, "c2")),
            # With a new call beside it the round still runs the new call.
            _tool_round(dict(failing, id="c3"), _make_tool_call("echo", {"text": "yo"}, "c4")),
            _make_litellm_response(content="done"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 1
        assert [r.result_status for r in result.tool_calls_made] == [
            "error", "success", "refused_repeat", "success"
        ]
        assert result.text == "done" and not result.hit_limit

    @pytest.mark.asyncio
    async def test_different_arguments_still_run(self):
        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="nope", status="error"),
             ToolResult(content="found it", status="success")]
        )
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(_make_tool_call("flaky", {"q": {"x": 1}}, "c1")),
            _tool_round(_make_tool_call("flaky", {"q": {"x": 2}}, "c2")),
            _make_litellm_response(content="done"),
        ])
        await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 2

    @pytest.mark.asyncio
    async def test_a_timeout_gets_one_more_try(self):
        reg, calls = _registry_with_failing_tool([TimeoutError("slow")])
        call = _make_tool_call("flaky", {"q": {"x": 1}}, "c1")
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(call),
            _tool_round(dict(call, id="c2")),
            _tool_round(dict(call, id="c3")),
            _make_litellm_response(content="it keeps timing out"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 2
        # The second identical round meets the identical-round brake, which
        # answers from what was gathered.
        assert [r.result_status for r in result.tool_calls_made] == ["error", "error"]
        assert result.limit_reason == "repeat"

    @pytest.mark.asyncio
    async def test_a_retried_timeout_is_refused_after_its_second_failure(self):
        reg, calls = _registry_with_failing_tool([TimeoutError("slow")])
        call = _make_tool_call("flaky", {"q": {"x": 1}}, "c1")
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(call),
            _tool_round(_make_tool_call("echo", {"text": "a"}, "e1"), dict(call, id="c2")),
            _tool_round(dict(call, id="c3"), _make_tool_call("echo", {"text": "b"}, "e2")),
            _make_litellm_response(content="it keeps timing out"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 2
        assert [r.result_status for r in result.tool_calls_made if r.name == "flaky"] == [
            "error", "error", "refused_repeat"
        ]

    @pytest.mark.asyncio
    async def test_cut_off_arguments_are_never_refused(self):
        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="ok", status="success")]
        )
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(_raw_call("flaky", '{"q": {"x"', "c1")),
            _tool_round(_raw_call("flaky", '{"q": {"x"', "c2")),
            _tool_round(_make_tool_call("flaky", {"q": {"x": 1}}, "c3")),
            _make_litellm_response(content="done"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        # Two bad-argument rounds hit the identical-round brake, not a refusal.
        assert "refused_repeat" not in [r.result_status for r in result.tool_calls_made]

    @pytest.mark.asyncio
    async def test_identical_successful_rounds_still_brake(self):
        reg, calls = _registry_with_failing_tool(
            [ToolResult(content="ok", status="success")]
        )
        call = _make_tool_call("flaky", {"q": {"x": 1}}, "c1")
        mock_llm = MagicMock()
        mock_llm.acompletion = AsyncMock(side_effect=[
            _tool_round(call), _tool_round(dict(call, id="c2")),
            _make_litellm_response(content="answer"),
        ])
        result = await AgentLoop(registry=reg, litellm_client=mock_llm).run(
            messages=[{"role": "user", "content": "go"}], model="m"
        )
        assert len(calls) == 2 and result.limit_reason == "repeat"


def test_tool_call_key_ignores_order_and_spacing():
    from app.tool_pipeline import tool_call_key

    assert tool_call_key("t", {"a": {"y": 1, "x": [1, 2]}, "b": 2}) == tool_call_key(
        "t", {"b": 2, "a": {"x": [1, 2], "y": 1}}
    )
    assert tool_call_key("t", {"a": 1}) != tool_call_key("u", {"a": 1})


def test_repo_guidance_forbids_web_search_for_private_repos():
    from app.prompt_tools import (
        NO_WEB_FOR_PRIVATE_RULE, indexed_repos_context, repo_priority_context,
    )

    assert NO_WEB_FOR_PRIVATE_RULE in repo_priority_context("x", "https://github.com/o/x")
    assert NO_WEB_FOR_PRIVATE_RULE in indexed_repos_context(["- o/x"], code_search=True)


async def test_repo_search_timeout_stays_retryable():
    """PR 99 review: a timeout under a repository tool may be retried."""
    from app import tools
    from app.tools import ToolExecutionError

    async def timed_out():
        try:
            raise TimeoutError("slow")
        except Exception as e:
            raise ToolExecutionError(f"Failed to search repository: {e}") from e

    async def denied():
        raise ToolExecutionError("Access denied.")

    assert (await tools._repo_tool_result(timed_out())).retryable is True
    assert (await tools._repo_tool_result(denied())).retryable is False
