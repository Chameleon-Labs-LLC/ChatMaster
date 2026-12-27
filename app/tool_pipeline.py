"""Event-driven tool pipeline with multi-round agentic tool calling."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Coroutine, Dict, List, Literal, Optional

from app.errors import safe_error_text

logger = logging.getLogger(__name__)


class TurnStopped(Exception):
    """Raised by a ``before_call`` hook to end the turn with no further
    model call, for example when the requester lost access to a recalled
    file the model already read (ops #180). The loop never retries it or
    turns it into a reply; the caller handles it."""


# ---------------------------------------------------------------------------
# Core data types
# ---------------------------------------------------------------------------


@dataclass
class ToolResult:
    """Standardized return type from tool execution."""

    content: str
    status: Literal["success", "error"]
    deferred_action: Optional[Any] = None
    metadata: Optional[dict] = None
    # A failure that may pass on its own (a timeout, a dropped connection):
    # the same call gets one more try in the turn before it is refused.
    retryable: bool = False


@dataclass
class ToolContext:
    """Runtime context passed to tool handlers."""

    channel_id: Optional[int] = None
    guild_id: Optional[int] = None
    user_id: Optional[int] = None
    discord_channel: Optional[Any] = None
    storage: Optional[Any] = None
    attachment_cache: Optional[dict] = None
    # Tools this requester may not use here (#112): left out of the model's
    # tool list, and refused if called anyway.
    blocked_tools: frozenset = field(default_factory=frozenset)


@dataclass
class ToolCallRecord:
    """Audit record for a single tool invocation."""

    name: str
    arguments: dict
    result_status: str
    duration_ms: float
    # The call succeeded and read verified public repositories only.
    public_repo_read: bool = False


_POLICY_BLOCK_NAMES = ("ContentPolicyViolationError", "LLMBlockedError")


def is_policy_block(exc: BaseException) -> bool:
    """A safety/policy refusal, including subclasses: never retried on
    another model, unlike an ordinary model failure."""
    return any(c.__name__ in _POLICY_BLOCK_NAMES for c in type(exc).__mro__)


@dataclass
class AgentLoopResult:
    """Result of running the agent loop to completion."""

    text: str
    deferred_actions: list
    iterations: int
    tool_calls_made: List[ToolCallRecord]
    hit_limit: bool = False
    thinking_content: Optional[str] = None
    # A model call failed after tools had queued work; the queued work is
    # returned instead of raising (the caller should still treat the turn as
    # failed, e.g. leave report mode).
    follow_up_failed: bool = False
    # Which brake stopped the loop when hit_limit is True: "iterations" or
    # "repeat". The loop has no time limit.
    limit_reason: Optional[str] = None


# ---------------------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------------------


@dataclass
class ToolDefinition:
    """A registered tool with its schema and handler."""

    name: str
    description: str
    parameters: dict
    execution_mode: Literal["inline", "deferred"]
    handler: Callable[..., Coroutine[Any, Any, ToolResult]]


class ToolRegistry:
    """Registry for tool definitions with decorator-based registration."""

    def __init__(self) -> None:
        self.tools: Dict[str, ToolDefinition] = {}

    def register(
        self,
        name: str,
        description: str,
        parameters: dict,
        execution_mode: Literal["inline", "deferred"] = "inline",
    ):
        """Decorator to register a tool handler.

        Usage::

            @registry.register(
                name="search_codebase",
                description="Search indexed code",
                parameters={...},
            )
            async def search_codebase(*, query: str, ctx: ToolContext) -> ToolResult:
                ...
        """

        def decorator(func):
            self.tools[name] = ToolDefinition(
                name=name,
                description=description,
                parameters=parameters,
                execution_mode=execution_mode,
                handler=func,
            )
            return func

        return decorator

    def get_openai_schemas(self, exclude=()) -> List[Dict[str, Any]]:
        """Return tool definitions in OpenAI function-calling format,
        leaving out the names in ``exclude``."""
        return [
            {
                "type": "function",
                "function": {
                    "name": td.name,
                    "description": td.description,
                    "parameters": td.parameters,
                },
            }
            for td in self.tools.values()
            if td.name not in exclude
        ]

    async def execute(
        self,
        tool_name: str,
        arguments: dict,
        ctx: ToolContext,
    ) -> ToolResult:
        """Execute a registered tool by name with error handling.

        Parameters
        ----------
        tool_name:
            Name of the tool to invoke (must be registered).
        arguments:
            Keyword arguments forwarded to the handler.
        ctx:
            Runtime context injected as ``ctx=`` keyword argument.

        A tool runs for as long as it needs. Tools that reach the network or
        run a subprocess carry their own hang guards.
        """
        if tool_name not in self.tools:
            return ToolResult(content=f"Unknown tool: {tool_name}", status="error")
        if tool_name in (getattr(ctx, "blocked_tools", None) or ()):
            return ToolResult(
                content=f"{tool_name} is not available to this user here.",
                status="error",
            )

        tool_def = self.tools[tool_name]
        try:
            return await tool_def.handler(**arguments, ctx=ctx)
        except Exception as e:
            logger.error("Tool %s failed: %s", tool_name, e, exc_info=True)
            return ToolResult(
                content=f"Tool error: {safe_error_text(e)}",
                status="error",
                retryable=isinstance(e, (TimeoutError, ConnectionError)),
            )


# ---------------------------------------------------------------------------
# AgentLoop
# ---------------------------------------------------------------------------


# Prefix on a tool message whose tool failed, so the model cannot mistake the
# error text for a result.
TOOL_FAILED_MARKER = "[TOOL FAILED: {name}] "

# Fed back instead of running a call that already failed with the same
# arguments in this turn (ops #157).
_REFUSED_REPEAT = (
    "Not run: this exact call already failed in this turn ({error}). Running "
    "it again would fail the same way. Change the arguments, use a different "
    "tool, or tell the user what failed."
)

# Status recorded in ToolCallRecord for a call refused as a repeat.
REFUSED_REPEAT_STATUS = "refused_repeat"


def tool_call_key(tool_name: str, tool_args: dict) -> str:
    """The identity of a call: its name and canonical arguments (key order
    and spacing do not matter; nested objects are sorted too)."""
    return json.dumps(
        [tool_name, tool_args], sort_keys=True, default=str, separators=(",", ":")
    )


_FINAL_ANSWER_NOTE = (
    "[System note: no more tool calls are available for this turn. Answer the "
    "user now from the tool results above. Say plainly what you could not "
    "check or confirm; do not guess.]"
)

# A reply that hit its output cap before writing anything is retried once
# with this larger cap (never more than the model can write).
_LENGTH_RETRY_FACTOR = 4
_LENGTH_RETRY_MIN_TOKENS = 4096


class AgentLoop:
    """Multi-round LLM + tool execution loop.

    Repeatedly calls the LLM, executes any requested tools, feeds results
    back, and loops until the LLM produces a final text response or a brake
    (the iteration cap, or the same tool round asked for twice) stops it.

    There is no time limit: a turn takes as long as its model calls and tools
    take. When a brake stops the loop after tool work, the model gets one
    last call, without tools, to answer from what was gathered.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        litellm_client: Any,
        max_iterations: int = 5,
        on_tool_start: Optional[Callable] = None,
        on_tool_end: Optional[Callable] = None,
    ) -> None:
        self.registry = registry
        self.litellm = litellm_client
        self.max_iterations = max_iterations
        self._on_tool_start = on_tool_start
        self._on_tool_end = on_tool_end

    def _preview_call(self, tool_name: str, tool_args: dict) -> tuple[str, dict]:
        """The tool name and arguments the progress callbacks may show.

        The model writes both, so neither is shown unless the registry knows
        it (ops #194): an unregistered tool name shows as "unknown_tool" with
        no arguments, and an argument key the tool's schema does not declare
        is left out."""
        tool_def = self.registry.tools.get(tool_name)
        if tool_def is None:
            return "unknown_tool", {}
        declared = (tool_def.parameters or {}).get("properties") or {}
        return tool_name, {k: v for k, v in tool_args.items() if k in declared}

    async def run(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        tool_context: Optional[ToolContext] = None,
        fallback_llm_kwargs: Optional[Dict[str, Any]] = None,
        before_call: Optional[Callable[[], Any]] = None,
        after_reply: Optional[Callable[[], Any]] = None,
        **llm_kwargs,
    ) -> AgentLoopResult:
        """Run the agentic loop to completion.

        Parameters
        ----------
        messages:
            The conversation history (mutated in-place with assistant / tool
            messages during the loop).
        model:
            LiteLLM model identifier (e.g. ``"gpt-4"``).
        tool_context:
            Optional :class:`ToolContext` forwarded to every tool handler.
        fallback_llm_kwargs:
            Complete ``acompletion`` kwargs (including ``model``) to retry
            with, once, if a call raises: for example the main model when a
            report model times out. Later rounds keep using the fallback.
        before_call:
            Optional sync callback run right before every model call (each
            round, the fallback retry and the final answer). The caller
            uses it to check access once more and take out what the
            requester can no longer read (ops #180). If it raises, the run
            stops and the error reaches the caller: nothing is sent.
        after_reply:
            Optional sync callback run once the model has replied, before
            its reply is acted on: right after each response, before each
            tool call is shown or run, and before text or queued work is
            returned. If it raises (for example :class:`TurnStopped`), the
            run stops there (ops #180).
        **llm_kwargs:
            Extra keyword arguments forwarded to ``litellm.acompletion``.

        Returns
        -------
        AgentLoopResult
            Contains the final text, deferred actions, tool audit trail, and
            whether a brake stopped the loop.
        """
        ctx = tool_context or ToolContext()
        # Calls that failed in this run, by tool_call_key, with their error
        # text: the same call is refused instead of run again (ops #157).
        failed_calls: Dict[str, str] = {}
        # Retryable failures already given their one extra try.
        retried_calls: set = set()
        iteration = 0
        deferred_actions: list = []
        tool_calls_made: List[ToolCallRecord] = []
        last_text = ""
        thinking_content: Optional[str] = None
        previous_tool_round_signature: Optional[str] = None
        repeated_tool_rounds = 0

        # Inject tool schemas into the LLM request when tools are available
        schemas = self.registry.get_openai_schemas(exclude=ctx.blocked_tools)
        if schemas:
            llm_kwargs["tools"] = schemas
            llm_kwargs["tool_choice"] = "auto"

        def _replied() -> None:
            if after_reply is not None:
                after_reply()

        async def _stopped(reason: str, canned: str) -> AgentLoopResult:
            text = ""
            # Queued work (a report, a file) is handled by the caller from
            # the text the model already gave; don't talk over it.
            if iteration > 0 and not deferred_actions:
                text = await self._final_answer(
                    messages, model, llm_kwargs, before_call=before_call
                )
            if iteration > 0:
                _replied()
            return AgentLoopResult(
                text=text or last_text or canned,
                deferred_actions=deferred_actions,
                iterations=iteration,
                tool_calls_made=tool_calls_made,
                hit_limit=True,
                thinking_content=thinking_content,
                limit_reason=reason,
            )

        while True:
            # --- Brake: iteration cap ---
            if iteration >= self.max_iterations:
                return await _stopped(
                    "iterations", "I reached the maximum number of tool iterations."
                )

            # --- Call the LLM ---
            if before_call is not None:
                before_call()
            try:
                resp = await self.litellm.acompletion(
                    model=model, messages=messages, **llm_kwargs
                )
            except TurnStopped:
                raise
            except Exception as exc:
                # A safety/policy block is not a model failure: never retry it
                # on another model.
                blocked = is_policy_block(exc)
                if (not blocked and fallback_llm_kwargs
                        and fallback_llm_kwargs.get("model") not in (None, model)):
                    fb = dict(fallback_llm_kwargs)
                    fallback_llm_kwargs = None
                    logger.warning(
                        "AgentLoop call to %s failed (%s: %s); retrying with %s",
                        model, type(exc).__name__, str(exc)[:200], fb["model"],
                    )
                    model = fb.pop("model")
                    if schemas:
                        fb["tools"] = schemas
                        fb["tool_choice"] = "auto"
                    llm_kwargs = fb
                    continue
                if deferred_actions and not blocked:
                    # A tool already queued work (e.g. create_report). Keep it
                    # (a policy block still propagates, below).
                    # rather than losing it to an error on the follow-up call.
                    logger.warning(
                        "AgentLoop follow-up call to %s failed (%s: %s); "
                        "returning %d queued action(s)",
                        model, type(exc).__name__, str(exc)[:200], len(deferred_actions),
                    )
                    _replied()
                    return AgentLoopResult(
                        text=last_text,
                        deferred_actions=deferred_actions,
                        iterations=iteration,
                        tool_calls_made=tool_calls_made,
                        hit_limit=False,
                        thinking_content=thinking_content,
                        follow_up_failed=True,
                    )
                raise
            # The reply may draw on everything the model was sent: check
            # before acting on it (ops #180).
            _replied()
            choice = resp["choices"][0]
            message = choice.get("message", {})
            content = message.get("content") or ""
            tool_calls = message.get("tool_calls", [])

            if content.strip():
                last_text = content

            # No tool calls -> we have the final answer
            if not tool_calls:
                if (not content.strip() and not deferred_actions
                        and choice.get("finish_reason") == "length"):
                    # The output cap ran out before any words, usually on a
                    # thinking model whose hidden reasoning counts against
                    # it once many tool results fill the context. Ask once
                    # more with a larger cap before giving up. Text from an
                    # earlier round ("Let me check...") is only a fallback.
                    retry_text = await self._retry_after_length(
                        messages, model, llm_kwargs,
                        note=_FINAL_ANSWER_NOTE if iteration > 0 else None,
                        before_call=before_call,
                    )
                    if retry_text:
                        last_text = retry_text
                        _replied()
                if not last_text and not deferred_actions:
                    logger.warning(
                        "AgentLoop got an empty final response from model %s "
                        "(finish_reason=%s, iterations=%d, tool_calls=%d) — "
                        "the user would see no reply",
                        model,
                        choice.get("finish_reason"),
                        iteration,
                        len(tool_calls_made),
                    )
                return AgentLoopResult(
                    text=last_text,
                    deferred_actions=deferred_actions,
                    iterations=iteration,
                    tool_calls_made=tool_calls_made,
                    hit_limit=False,
                    thinking_content=thinking_content,
                )

            current_tool_round_signature = json.dumps(
                [
                    {
                        "name": tc.get("function", {}).get("name", ""),
                        "arguments": tc.get("function", {}).get("arguments", "{}"),
                    }
                    for tc in tool_calls
                ],
                sort_keys=True,
            )
            if current_tool_round_signature == previous_tool_round_signature:
                repeated_tool_rounds += 1
            else:
                previous_tool_round_signature = current_tool_round_signature
                repeated_tool_rounds = 1

            # Append the assistant message (with tool_calls) to history
            messages.append(message)
            refused_in_round = 0

            # --- Execute each tool call ---
            for tc in tool_calls:
                function = tc.get("function", {})
                tool_name = function.get("name", "")
                tool_args_str = function.get("arguments", "{}")
                if not tool_args_str:
                    # Some providers send "" for a tool without parameters.
                    # Run it as {}, and store "{}" so the next request is valid.
                    tool_args_str = "{}"
                    try:
                        function["arguments"] = "{}"
                    except TypeError:
                        pass
                bad_args = False
                try:
                    tool_args = json.loads(tool_args_str or "{}")
                    if not isinstance(tool_args, dict):
                        raise ValueError("arguments are not a JSON object")
                except (json.JSONDecodeError, ValueError):
                    # Often output cut off by the token limit. Calling the tool
                    # with {} only produces a confusing missing-argument error.
                    logger.warning(
                        "AgentLoop: invalid JSON arguments for %s from %s "
                        "(finish_reason=%s, %d chars)",
                        tool_name, model, choice.get("finish_reason"), len(tool_args_str or ""),
                    )
                    tool_args, bad_args = {}, True
                    # The malformed text is already in the assistant message
                    # appended above; some providers reject the whole next
                    # request over it. Replace it with an empty object.
                    try:
                        function["arguments"] = "{}"
                    except TypeError:
                        pass

                # Check again after the awaits of earlier tools, before this
                # call's arguments are shown or run (ops #180).
                _replied()

                # Callback: tool starting
                if self._on_tool_start:
                    await self._on_tool_start(*self._preview_call(tool_name, tool_args))

                tool_start = time.monotonic()
                call_key = None if bad_args else tool_call_key(tool_name, tool_args)
                refused = False
                if bad_args:
                    # Not recorded as a failure: a retry with complete
                    # arguments is the intended recovery.
                    result = ToolResult(
                        content=(
                            f"Error: the arguments for {tool_name} were not valid JSON "
                            "(possibly cut off). Call the tool again with complete arguments."
                        ),
                        status="error",
                    )
                elif call_key in failed_calls:
                    refused = True
                    refused_in_round += 1
                    logger.info(
                        "AgentLoop refused a repeat of failed call %s", tool_name
                    )
                    result = ToolResult(
                        content=_REFUSED_REPEAT.format(error=failed_calls[call_key]),
                        status="error",
                    )
                else:
                    result = await self.registry.execute(tool_name, tool_args, ctx)
                    if result.status == "error":
                        if result.retryable and call_key not in retried_calls:
                            retried_calls.add(call_key)
                        else:
                            failed_calls[call_key] = (
                                " ".join((result.content or "no error text").split())[:300]
                            )
                tool_duration = (time.monotonic() - tool_start) * 1000

                tool_calls_made.append(
                    ToolCallRecord(
                        name=tool_name,
                        arguments=tool_args,
                        result_status=REFUSED_REPEAT_STATUS if refused else result.status,
                        duration_ms=tool_duration,
                        public_repo_read=(
                            result.status == "success"
                            and (result.metadata or {}).get("public_repo_read") is True
                        ),
                    )
                )

                # Collect deferred actions (not fed back to LLM)
                if result.deferred_action:
                    deferred_actions.append(result.deferred_action)

                # Callback: tool finished
                if self._on_tool_end:
                    await self._on_tool_end(*self._preview_call(tool_name, tool_args), result)

                # Feed tool output back to the LLM conversation
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id", ""),
                        "name": tool_name,
                        "content": (
                            TOOL_FAILED_MARKER.format(name=tool_name) + result.content
                            if result.status == "error"
                            else result.content
                        ),
                    }
                )

            iteration += 1

            if refused_in_round == len(tool_calls):
                # Every call in the round already failed: stop asking for
                # tools and let the model tell the user what failed.
                logger.warning(
                    "AgentLoop round held only repeats of failed calls; stopping after %d iterations",
                    iteration,
                )
                return await _stopped(
                    "repeat", "A tool I needed failed, and trying it again would fail the same way."
                )

            if repeated_tool_rounds >= 2:
                logger.warning(
                    "AgentLoop detected repeated identical tool round; stopping after %d iterations",
                    iteration,
                )
                return await _stopped(
                    "repeat", "I got stuck repeating the same tool request."
                )

    async def _retry_after_length(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        llm_kwargs: Dict[str, Any],
        note: Optional[str],
        before_call: Optional[Callable[[], Any]] = None,
    ) -> str:
        """Ask once more, with a larger output cap and tools switched off,
        after a reply that hit the cap before writing anything. Returns ""
        when the cap can't grow or the retry also says nothing."""
        token_param = (
            "max_completion_tokens" if "max_completion_tokens" in llm_kwargs
            else "max_tokens"
        )
        current = llm_kwargs.get(token_param)
        budget = max(_LENGTH_RETRY_MIN_TOKENS, (current or 0) * _LENGTH_RETRY_FACTOR)
        try:
            from app.model_config import get_model_config
            budget = min(budget, get_model_config(model).max_output_tokens)
        except Exception:  # an unknown model keeps the plain budget
            pass
        if current is not None and budget <= current:
            logger.warning(
                "AgentLoop reply from %s hit its output cap (%s) with no text, "
                "and the cap cannot grow; not retrying", model, current,
            )
            return ""
        logger.warning(
            "AgentLoop reply from %s hit its output cap (%s) with no text; "
            "retrying once with %d", model, current, budget,
        )
        kwargs = dict(llm_kwargs)
        kwargs[token_param] = budget
        text = await self._final_answer(
            messages, model, kwargs, before_call=before_call,
            note=note, retry_on_length=False,
        )
        logger.info(
            "AgentLoop retry with a larger output cap %s",
            "produced a reply" if text else "was empty too",
        )
        return text

    async def _final_answer(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        llm_kwargs: Dict[str, Any],
        before_call: Optional[Callable[[], Any]] = None,
        note: Optional[str] = _FINAL_ANSWER_NOTE,
        retry_on_length: bool = True,
    ) -> str:
        """One last model call, with tools switched off, so the work the tools
        already did reaches the user. Returns "" when the call fails or says
        nothing; the caller then falls back to the earlier text. ``note``
        is the instruction appended for this call; None sends the history
        as it is. A reply cut off by the output cap before any text is
        asked for once more with a larger cap, unless ``retry_on_length``
        is off (the retry itself)."""
        kwargs = dict(llm_kwargs)
        if "tools" in kwargs:
            # Keep the schemas: the history holds tool messages, and some
            # providers reject those when no tools are declared.
            kwargs["tool_choice"] = "none"
        extra = [{"role": "user", "content": note}] if note else []
        if before_call is not None:
            before_call()
        try:
            resp = await self.litellm.acompletion(
                model=model, messages=messages + extra, **kwargs
            )
            choice = resp["choices"][0]
            message = choice.get("message", {})
            if message.get("tool_calls"):
                return ""
            text = (message.get("content") or "").strip()
        except TurnStopped:
            raise
        except Exception as exc:
            if is_policy_block(exc):
                raise
            logger.warning(
                "AgentLoop final answer call to %s failed (%s: %s)",
                model, type(exc).__name__, str(exc)[:200],
            )
            return ""
        if not text and retry_on_length and choice.get("finish_reason") == "length":
            return await self._retry_after_length(
                messages, model, llm_kwargs, note=note, before_call=before_call,
            )
        return text
