from __future__ import annotations
import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.config import LLMSettings
from app.errors import safe_error_text

# Model ids that 400'd on function tools + reasoning_effort (GPT-5.6+ on
# chat/completions). Learned at runtime so subsequent calls send an explicit
# reasoning_effort='none' up front instead of paying a 400 round-trip.
_TOOLS_REQUIRE_EFFORT_NONE: set = set()
from app.llm_auth import check_anthropic_auth, check_gemini_auth, log_auth_status
from app.tools import web_search, ToolExecutionError, get_available_tools, execute_tool, FileGenerationRequest, ChannelSearchRequest, ReportCreationRequest
from app.prompt_tools import legacy_tool_guidance
from app.model_config import (
    get_model_config,
    get_max_tokens_for_model,
    detect_thinking_request,
    get_thinking_params,
    supports_thinking,
    get_model_info,
    resolve_model_name,
)
from app.model_registry import resolve

log = logging.getLogger("llm")

# How long a chat model call may stay silent before it is treated as a dead
# connection. Not a response-time budget: no real answer takes this long.
LLM_HANG_GUARD_SECONDS = 600

# A provider that answers "overloaded" (HTTP 503/529, e.g. Gemini's "high
# demand") usually recovers within seconds: retry after these waits before
# the turn fails (auto-report #430).
OVERLOAD_RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0)
_OVERLOAD_STATUS = (503, 529)
_OVERLOAD_TEXT = ("overloaded", "high demand", "service unavailable", "unavailable")


def is_provider_overload(exc: BaseException) -> bool:
    """Whether an error is a model provider's temporary overload (HTTP 503 or
    529, or litellm's ServiceUnavailableError), not a fault in the request.
    Rate limits (429) are not counted: a retry seconds later rarely helps."""
    status = getattr(exc, "status_code", None)
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    if status in _OVERLOAD_STATUS:
        return True
    if type(exc).__name__ == "ServiceUnavailableError":
        return True
    if status in (None, 500) and type(exc).__name__ in ("InternalServerError", "APIError"):
        text = str(exc).lower()
        return any(t in text for t in _OVERLOAD_TEXT)
    return False
log_interactions = logging.getLogger("llm.interactions")



class _BeforeSendFailed(Exception):
    """Carries an exception from ``complete``'s ``before_send`` hook past its
    safety-block classification, so it is re-raised unchanged."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error

class LLMBlockedError(Exception):
    """Raised when the provider returns a safety/content policy block."""


class LLMClient:
    """Thin async wrapper around litellm for configurable providers/models.

    - Supports OpenAI, Anthropic, and Google Gemini via litellm using the
      configured model name and API keys.
    - Provides a single async `complete` call that accepts OpenAI-style
      chat `messages`.
    - Detects common safety/blocked signals and raises LLMBlockedError.
    """

    def __init__(self, settings: LLMSettings):
        self.settings = settings
        # Defer import to runtime so tests without dependency still import config
        try:
            import litellm  # type: ignore
        except Exception as e:  # pragma: no cover
            log.error("litellm not installed: %s", e)
            raise
        self._litellm = litellm  # store module
        # Drop unsupported params automatically (e.g., gpt-5 disallowing temperature)
        try:
            self._litellm.drop_params = True  # type: ignore[attr-defined]
        except Exception:
            pass
        # Suppress provider debug banners / ANSI prints
        try:
            self._litellm.suppress_debug_info = True  # type: ignore[attr-defined]
        except Exception:
            pass
        # Suppress verbose per-request logging from litellm
        try:
            import logging as litellm_logging
            litellm_logging.getLogger("LiteLLM").setLevel(litellm_logging.WARNING)
            litellm_logging.getLogger("litellm").setLevel(litellm_logging.WARNING)
        except Exception:
            pass

        # Configure API keys via environment fallbacks in LLMSettings
        # litellm will read from env automatically if set; we also pass api_base when present
        # Note: users should export OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY
        # or set them via config which we place in env here.
        import os

        if settings.openai_api_key and not os.environ.get("OPENAI_API_KEY"):
            os.environ["OPENAI_API_KEY"] = settings.openai_api_key
        if settings.anthropic_api_key and not os.environ.get("ANTHROPIC_API_KEY"):
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        if settings.gemini_api_key and not os.environ.get("GEMINI_API_KEY"):
            # litellm expects GOOGLE API key with GEMINI? It supports `GEMINI_API_KEY`
            os.environ["GEMINI_API_KEY"] = settings.gemini_api_key
        if settings.serper_api_key and not os.environ.get("SERPER_API_KEY"):
            os.environ["SERPER_API_KEY"] = settings.serper_api_key

        # Log authentication status for debugging
        log_auth_status()

        self._api_base = settings.api_base or None
        self._model = resolve_model_name(settings.model)
        # Chat calls have no time limit of their own (llm.timeout_s does not
        # apply to them). This is only a guard against a connection that
        # never answers.
        self._timeout = LLM_HANG_GUARD_SECONDS

        # Use model-specific max tokens from model_config, with settings override
        model_config = get_model_config(self._model)
        if settings.max_tokens and settings.max_tokens > 800:
            # User specified a custom max_tokens in config, respect it
            self._max_tokens = settings.max_tokens
        else:
            # Use model's default output tokens (optimized per model)
            self._max_tokens = model_config.default_output_tokens

        # Store model config for later use
        self._model_config = model_config
        log.info(f"Model config: {get_model_info(self._model)}, using max_tokens={self._max_tokens}")

        self._system_prompt = settings.system_prompt or (
            "You are ChatMaster, a helpful Discord assistant for the Chameleon Labs community. Be concise."
        )
        self._enable_tools = settings.enable_tools
        self._max_tool_iterations = settings.max_tool_iterations

    async def _acompletion_compat(self, **kwargs):
        """:meth:`_acompletion_unguarded` under the dead-connection guard.

        The ``timeout`` kwarg applies to each attempt, and a provider SDK may
        retry a silent attempt, so the guard is also applied once here, around
        the whole call with its retries.
        """
        try:
            return await asyncio.wait_for(
                self._acompletion_unguarded(**kwargs), timeout=LLM_HANG_GUARD_SECONDS
            )
        except asyncio.TimeoutError:
            model = str(kwargs.get("model") or "")
            raise self._litellm.exceptions.Timeout(
                message=f"No answer from {model} in {LLM_HANG_GUARD_SECONDS} seconds",
                model=model,
                llm_provider="",
            ) from None

    async def _acompletion_unguarded(self, **kwargs):
        """litellm.acompletion with self-healing for params newer Anthropic
        models reject (sampling removed on 4.7+/Fable; thinking must be
        adaptive) and newer OpenAI models reject (max_tokens, temperature,
        tools+reasoning). Covers models the static config doesn't know about
        yet: strip/adjust the offending param on the API error and retry once.
        """
        # Run right before the self-healing retry below, a second model call
        # after an await: the caller checks access once more (ops #180).
        before_retry = kwargs.pop("_before_retry", None)
        # GPT-5.6+ has a server-side default reasoning effort and rejects
        # function tools unless reasoning_effort is explicitly 'none' on
        # chat/completions — even when the request never included the param.
        # Models that already taught us that skip the wasted 400.
        if (
            "tools" in kwargs
            and kwargs.get("model") in _TOOLS_REQUIRE_EFFORT_NONE
            and kwargs.get("reasoning_effort") != "none"
        ):
            kwargs = {**kwargs, "reasoning_effort": "none"}
        # One overload-retry budget for this call, the self-healing retry
        # below included: at most OVERLOAD_RETRY_DELAYS of waiting in all.
        overload_waits = list(OVERLOAD_RETRY_DELAYS)
        try:
            return await self._acompletion_overload_retry(kwargs, before_retry, overload_waits)
        except Exception as e:
            msg = str(e)
            retry_kwargs = None
            if "temperature" in kwargs and (
                "`temperature` is deprecated" in msg  # Anthropic 4.7+/Fable
                or "'temperature' does not support" in msg  # OpenAI reasoning models
            ):
                retry_kwargs = {k: v for k, v in kwargs.items() if k != "temperature"}
                log.warning(
                    "Model %s rejected temperature; retrying without it", kwargs.get("model")
                )
            elif '"thinking.type.enabled" is not supported' in msg:
                retry_kwargs = {
                    k: v for k, v in kwargs.items()
                    if k not in ("reasoning_effort", "budget_tokens")
                }
                retry_kwargs["thinking"] = {"type": "adaptive"}
                log.warning(
                    "Model %s rejected thinking.type.enabled; retrying with adaptive thinking",
                    kwargs.get("model"),
                )
            elif "max_tokens" in kwargs and "'max_completion_tokens'" in msg:
                retry_kwargs = {k: v for k, v in kwargs.items() if k != "max_tokens"}
                retry_kwargs["max_completion_tokens"] = kwargs["max_tokens"]
                log.warning(
                    "Model %s rejected max_tokens; retrying with max_completion_tokens",
                    kwargs.get("model"),
                )
            elif (
                "tools" in kwargs
                and kwargs.get("reasoning_effort") != "none"
                and "Function tools with reasoning_effort are not supported" in msg
            ):
                # GPT-5.6+ rejects tools with any reasoning effort other than
                # an explicit 'none' on /v1/chat/completions — including the
                # model's own server-side default when we sent no effort at
                # all. Keep tools, drop thinking for this reply, and remember
                # the model so future calls send 'none' up front.
                retry_kwargs = dict(kwargs)
                retry_kwargs["reasoning_effort"] = "none"
                _TOOLS_REQUIRE_EFFORT_NONE.add(kwargs.get("model"))
                log.warning(
                    "Model %s rejected tools+reasoning_effort; retrying with reasoning_effort='none'",
                    kwargs.get("model"),
                )
            if retry_kwargs is None:
                raise
            if before_retry is not None:
                before_retry()
            return await self._acompletion_overload_retry(retry_kwargs, before_retry, overload_waits)

    async def _acompletion_overload_retry(self, kwargs: dict, before_retry=None, waits=None):
        """litellm.acompletion, retried after a short wait while the provider
        reports a temporary overload. ``waits`` is the remaining budget of
        waits, used up from the front and shared by the caller's calls.
        ``before_retry`` (the caller's last access check, ops #180) runs
        before each retry, after the wait."""
        if waits is None:
            waits = list(OVERLOAD_RETRY_DELAYS)
        while True:
            try:
                return await self._litellm.acompletion(**kwargs)
            except Exception as e:
                if not waits or not is_provider_overload(e):
                    raise
                delay = waits.pop(0)
                log.warning(
                    "Model %s is overloaded (%s); retrying in %.0f s (%d more tries left after this)",
                    kwargs.get("model"), type(e).__name__, delay, len(waits),
                )
                await asyncio.sleep(delay)
                if before_retry is not None:
                    before_retry()

    @property
    def litellm_compat(self):
        """Drop-in for the litellm module whose ``acompletion`` routes through
        :meth:`_acompletion_compat`. Hand this (never the raw ``_litellm``) to
        consumers like ``tool_pipeline.AgentLoop`` so they get the same
        self-healing retries as the main completion path.
        """
        return SimpleNamespace(acompletion=self._acompletion_compat)

    def litellm_compat_checked(self, before_retry: Optional[Callable[[], Any]]):
        """:attr:`litellm_compat` whose self-healing retry first runs
        ``before_retry`` (a sync check, such as recalled-file access), so a
        retried request never skips the caller's last check (ops #180)."""
        if before_retry is None:
            return self.litellm_compat

        async def acompletion(**kwargs):
            return await self._acompletion_compat(_before_retry=before_retry, **kwargs)

        return SimpleNamespace(acompletion=acompletion)

    def build_system_messages(
        self,
        system_prompt: Optional[str],
        system_extras: Optional[List[str]],
        messages: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
        """Build system messages and strip system messages from user history.

        Returns (sys_msgs, user_msgs) tuple. sys_msgs is the system prompt
        plus any extras; user_msgs is the input messages with system-role
        messages removed.
        """
        prompt = system_prompt or self._system_prompt
        sys_msgs: List[Dict[str, str]] = [{"role": "system", "content": prompt}]
        if system_extras:
            for extra in system_extras:
                if extra:
                    sys_msgs.append({"role": "system", "content": extra})
        user_msgs = [m for m in messages if m.get("role") != "system"]
        return sys_msgs, user_msgs

    def bounded_output_tokens(
        self, budget: Optional[int], model_override: Optional[str] = None,
    ) -> Optional[int]:
        """An output-token cap for a turn that needs more room than usual.

        ``None`` for no budget, so the normal cap applies. Otherwise the
        budget, never below the normal cap and never above what the model
        can write.
        """
        if budget is None:
            return None
        config = get_model_config(resolve_model_name(model_override)) if model_override else self._model_config
        return min(max(budget, self._max_tokens), config.max_output_tokens)

    def build_llm_kwargs(
        self,
        model_override: Optional[str] = None,
        temperature: float = 0.6,
        max_tokens: Optional[int] = None,
        thinking_effort: Optional[str] = None,
        use_max_tokens: bool = False,
        user_msgs: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Build the kwargs dict for litellm.acompletion.

        Handles model resolution, temperature, max_tokens, thinking params,
        and api_base. Returns a dict ready for ``litellm.acompletion(**kwargs)``.
        """
        active_model = resolve_model_name(model_override) if model_override else self._model
        active_model_config = get_model_config(active_model) if model_override else self._model_config

        # Detect thinking mode from user messages if not explicitly set
        final_thinking_effort = thinking_effort
        if not final_thinking_effort and user_msgs:
            user_message = next((m for m in reversed(user_msgs) if m.get("role") == "user"), None)
            if user_message:
                content = user_message.get("content", "")
                if isinstance(content, list):
                    text_content = " ".join(
                        part.get("text", "") for part in content if part.get("type") == "text"
                    )
                else:
                    text_content = content
                final_thinking_effort = detect_thinking_request(text_content)

        kwargs: Dict[str, Any] = {
            "model": active_model,
            "timeout": self._timeout,
        }

        if temperature is not None and active_model_config.supports_temperature:
            kwargs["temperature"] = temperature

        # Newer OpenAI models only accept max_completion_tokens; litellm's DB
        # lags new releases, so pick the param from our own model config.
        token_param = (
            "max_completion_tokens"
            if active_model_config.uses_max_completion_tokens
            else "max_tokens"
        )
        if max_tokens is not None:
            kwargs[token_param] = max_tokens
        elif use_max_tokens:
            kwargs[token_param] = active_model_config.max_output_tokens
        elif final_thinking_effort in ('ultra', 'high'):
            thinking_tokens = min(
                active_model_config.default_output_tokens * 2,
                active_model_config.max_output_tokens
            )
            kwargs[token_param] = thinking_tokens
        else:
            kwargs[token_param] = self._max_tokens

        if final_thinking_effort and active_model_config.supports_thinking:
            thinking_params = get_thinking_params(active_model, final_thinking_effort)
            kwargs.update(thinking_params)

        if self._api_base:
            kwargs["api_base"] = self._api_base

        return kwargs

    async def complete(
        self,
        user_id: int,
        messages: List[Dict[str, Any]],
        temperature: float = 0.6,
        max_tokens: Optional[int] = None,
        system_extras: Optional[List[str]] = None,
        system_prompt_override: Optional[str] = None,
        username: Optional[str] = None,
        scope_name: Optional[str] = None,
        channel_name: Optional[str] = None,
        channel_id: Optional[int] = None,
        guild_id: Optional[int] = None,
        search_method: str = 'none',
        enable_search: bool = False,
        enable_tools: Optional[bool] = None,
        thinking_effort: Optional[str] = None,
        use_max_tokens: bool = False,
        model_override: Optional[str] = None,
        before_send: Optional[Callable[[], Any]] = None,
    ) -> str:
        """Call litellm with OpenAI-style messages. Returns assistant content.

        Supports multimodal content - messages can contain either string content
        or content arrays with text and image_url elements for vision models.

        Supports extended thinking/reasoning modes when the model supports it.
        Users can trigger thinking mode via plain language (e.g., "think hard",
        "ultrathink", "reason deeply") which is auto-detected from messages.

        Args:
            user_id: User ID for logging/tracking
            messages: Conversation history (content can be str or list for multimodal)
            temperature: Sampling temperature
            max_tokens: Max tokens to generate (None = model default)
            system_extras: Additional system messages to append
            system_prompt_override: Override base system prompt (e.g., for personality profiles)
            username: Optional username for logging (instead of ID)
            scope_name: Optional guild/scope name for logging
            channel_name: Optional channel name for logging
            guild_id: Guild the request originates from (None for DMs);
                binds repository-tool authorization to the guild
            search_method: Search method to use
            enable_search: Whether to enable web search
            enable_tools: Whether to enable tool calling
            thinking_effort: Explicit thinking effort level ('ultra', 'high', 'medium', 'low')
            use_max_tokens: If True, use model's maximum output tokens (for large file generation)
            model_override: Override the default model for this request
            before_send: Optional sync callback run right before the model
                call, after every other await here (a web search can run
                first). The caller uses it to check access once more and
                take out of ``messages`` what the requester can no longer
                read (ops #180). If it raises, nothing is sent.

        Raises LLMBlockedError on safety/content filter blocks, and re-raises
        other exceptions for the caller to handle/log. An exception from
        ``before_send`` is re-raised as it is, never read as a safety block.
        """
        # Check first too: the web search and the request log below read the
        # turn's text, so an unreadable recalled file must be gone before
        # them, not only before the model call (ops #180).
        if before_send is not None:
            before_send()

        def _checked() -> None:
            contents_before = [id(m.get("content")) for m in user_msgs]
            try:
                before_send()
            except Exception as hook_exc:
                raise _BeforeSendFailed(hook_exc) from hook_exc
            # As before the first call: a file taken out of the request
            # takes the web search results with it, since they may quote it.
            # In place, so a retry of this call doesn't resend them
            # (auto-report #430 review).
            if search_msg and contents_before != [id(m.get("content")) for m in user_msgs]:
                log.info("Dropped web search results: a file in the query is no longer available")
                conversation_messages[:] = [m for m in conversation_messages if m is not search_msg[0]]
                search_msg.clear()

        # Use override system prompt if provided, otherwise use configured default
        system_prompt = system_prompt_override if system_prompt_override else self._system_prompt
        sys_msgs: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if system_extras:
            for extra in system_extras:
                if extra:
                    sys_msgs.append({"role": "system", "content": extra})
        # Drop any system messages from user-maintained history to avoid duplication and
        # ensure our system messages are first
        user_msgs = [m for m in messages if m.get("role") != "system"]
        conversation_messages = sys_msgs + user_msgs
        # The web search results' system message, once added (see _checked).
        search_msg: List[Dict[str, str]] = []

        # Determine the active model (override or default), resolving aliases
        active_model = resolve_model_name(model_override) if model_override else self._model
        active_model_config = get_model_config(active_model) if model_override else self._model_config

        # Detect thinking mode from user messages if not explicitly set
        detected_thinking = None
        if not thinking_effort:
            # Check the latest user message for thinking triggers
            user_message = next((m for m in reversed(user_msgs) if m.get("role") == "user"), None)
            if user_message:
                content = user_message.get("content", "")
                if isinstance(content, list):
                    # Multimodal content - extract text parts
                    text_content = " ".join(
                        part.get("text", "") for part in content if part.get("type") == "text"
                    )
                else:
                    text_content = content
                detected_thinking = detect_thinking_request(text_content)

        # Final thinking effort (explicit > detected)
        final_thinking_effort = thinking_effort or detected_thinking

        # Build base kwargs for litellm
        kwargs: Dict[str, Any] = {
            "model": active_model,
            "timeout": self._timeout,
        }
        # Only pass temperature when the model still accepts it (Anthropic 4.7+/
        # Fable return 400); drop_params also removes params litellm knows about
        if temperature is not None and active_model_config.supports_temperature:
            kwargs["temperature"] = temperature

        # Determine max tokens:
        # 1. Explicit max_tokens parameter takes precedence
        # 2. use_max_tokens=True uses model's maximum (for large file generation)
        # 3. Thinking mode uses higher tokens automatically
        # 4. Fall back to model's default
        # Newer OpenAI models only accept max_completion_tokens; litellm's DB
        # lags new releases, so pick the param from our own model config.
        token_param = (
            "max_completion_tokens"
            if active_model_config.uses_max_completion_tokens
            else "max_tokens"
        )
        if max_tokens is not None:
            kwargs[token_param] = max_tokens
        elif use_max_tokens:
            kwargs[token_param] = active_model_config.max_output_tokens
            log.info(f"Using maximum tokens for {active_model}: {kwargs[token_param]}")
        elif final_thinking_effort in ('ultra', 'high'):
            # Thinking modes benefit from more output space
            # Use 2x default, capped at model max
            kwargs[token_param] = min(
                active_model_config.default_output_tokens * 2,
                active_model_config.max_output_tokens
            )
            log.info(f"Thinking mode ({final_thinking_effort}): using {kwargs[token_param]} tokens")
        else:
            kwargs[token_param] = self._max_tokens

        # Apply thinking/reasoning parameters if enabled
        if final_thinking_effort and active_model_config.supports_thinking:
            thinking_params = get_thinking_params(active_model, final_thinking_effort)
            kwargs.update(thinking_params)
            log.info(f"Extended thinking enabled: model={active_model}, effort={final_thinking_effort}")

            # Add system message about thinking mode
            thinking_notice = (
                f"[Extended thinking mode active at '{final_thinking_effort}' level. "
                "Take your time to reason through the problem thoroughly before responding.]"
            )
            sys_msgs.append({"role": "system", "content": thinking_notice})
            conversation_messages = sys_msgs + user_msgs
        elif final_thinking_effort and not active_model_config.supports_thinking:
            log.warning(f"Thinking requested but model {active_model} doesn't support it")

        if self._api_base:
            kwargs["api_base"] = self._api_base

        # Perform web search if enabled and query seems to need current information
        search_context = None
        if enable_search and search_method != 'none':
            # Get the user's latest message
            user_message = next((m for m in reversed(user_msgs) if m.get("role") == "user"), None)
            if user_message:
                # Extract text from content (handle both string and multimodal array)
                content = user_message.get("content", "")
                if isinstance(content, list):
                    # Multimodal content - extract text parts
                    query_text = " ".join(
                        part.get("text", "") for part in content if part.get("type") == "text"
                    )
                else:
                    query_text = content

                # Heuristic: check if query contains search-indicating keywords
                search_keywords = ["search", "find", "look up", "research", "what is", "who is", "when", "where",
                                   "latest", "current", "recent", "news", "today", "now", "2025", "2024"]
                needs_search = any(keyword in query_text.lower() for keyword in search_keywords)

                if needs_search:
                    try:
                        log.info("Performing web search for user %s: %s", user_id, query_text[:100])
                        snippets = await web_search(query_text, max_results=3)
                        if snippets:
                            search_context = (
                                "IMPORTANT: You DO have live web search access. Below are current search results fetched in real-time. "
                                "Use this information to provide accurate, up-to-date answers. DO NOT say you can't access current information.\n\n"
                                "Search Results:\n\n"
                                + "\n\n".join(snippets)
                            )
                            log.info("Found %d search results for user %s", len(snippets), user_id)
                    except ToolExecutionError as e:
                        log.warning("Web search failed for user %s: %s", user_id, e)
                        # Continue without search results rather than failing

        # Check again after the search await, before the request log below.
        # Results of a search that ran on a file now out of reach are
        # dropped: the snippets may quote it (ops #180).
        if before_send is not None:
            contents_before = [id(m.get("content")) for m in user_msgs]
            before_send()
            if search_context and contents_before != [id(m.get("content")) for m in user_msgs]:
                log.info("Dropped web search results: a file in the query is no longer available")
                search_context = None

        # Inject search context if we have it
        if search_context:
            search_msg.append({"role": "system", "content": search_context})
            sys_msgs.append(search_msg[0])
            conversation_messages = sys_msgs + user_msgs

        try:
            user_display = username or f"UserID:{user_id}"
            scope_display = scope_name or "DM"
            channel_display = channel_name or "Unknown"

            # Log the request (handle multimodal content in preview)
            def format_content_preview(content) -> str:
                """Format message content for logging, handling multimodal."""
                if isinstance(content, list):
                    # Multimodal content
                    parts = []
                    for item in content:
                        if item.get("type") == "text":
                            parts.append(item.get("text", "")[:50])
                        elif item.get("type") == "image_url":
                            parts.append("[IMAGE]")
                    return " ".join(parts)
                else:
                    return str(content)[:50]

            msg_preview = "; ".join([
                f"{m.get('role', '?')}:{format_content_preview(m.get('content', ''))}..."
                for m in conversation_messages[-3:]  # Last 3 messages only
            ])

            thinking_display = f"thinking={final_thinking_effort}" if final_thinking_effort else "thinking=off"
            log_interactions.info(
                "REQUEST,%s,%s,%s,%s,%s,%.1f,%d,%s,search=%s,%s",
                user_display,
                scope_display,
                channel_display,
                active_model,
                kwargs.get("max_tokens", kwargs.get("max_completion_tokens")),
                kwargs.get("temperature", 0.0),
                len(conversation_messages),
                json.dumps(msg_preview),
                "yes" if search_context else "no",
                thinking_display
            )

            # Enable native tool calling if configured
            # This allows LLM to call functions like create_file()
            # Use parameter if provided, otherwise use instance default
            tools_enabled = enable_tools if enable_tools is not None else self._enable_tools
            if tools_enabled:
                tools = get_available_tools()
                if tools:
                    kwargs["tools"] = tools
                    # Some models need tool_choice parameter
                    # "auto" means LLM decides when to use tools
                    kwargs["tool_choice"] = "auto"
                    log.info(f"Enabled {len(tools)} tools for user {user_id}: {[t['function']['name'] for t in tools]}")

                    # Detect if user is asking about channel messages/history
                    # Extract user message text for intent detection
                    user_text = ""
                    for msg in user_msgs:
                        if msg.get("role") == "user":
                            content = msg.get("content", "")
                            if isinstance(content, str):
                                user_text = content.lower()
                            elif isinstance(content, list):
                                for item in content:
                                    if item.get("type") == "text":
                                        user_text = item.get("text", "").lower()
                                        break
                            break

                    # Check for channel/message-related intent
                    channel_keywords = [
                        "channel", "messages", "said", "conversation", "chat history",
                        "summarize", "summary", "what was", "what did", "discussed",
                        "talked about", "since", "yesterday", "last week", "recent"
                    ]
                    is_channel_query = any(kw in user_text for kw in channel_keywords)

                    # Check for file creation intent - detect when user wants a file/attachment
                    file_creation_keywords = [
                        "create a file", "generate a file", "make a file", "write a file",
                        "create a script", "generate a script", "make a script", "write a script",
                        "create a config", "generate a config", "make a config",
                        "create code", "generate code", "write code",
                        "give me a file", "send me a file", "attachment",
                        "create a python", "generate a python", "write a python",
                        "create a bash", "generate a bash", "write a bash",
                        "create a json", "generate a json", "write a json",
                        "create a yaml", "generate a yaml", "write a yaml",
                        "create a csv", "generate a csv", "write a csv",
                        "make me a", "generate me a", "write me a",
                        "as a file", "as an attachment", "downloadable",
                        ".py file", ".js file", ".json file", ".yaml file", ".csv file",
                        ".sh file", ".bat file", ".md file", ".txt file",
                    ]
                    is_file_request = any(kw in user_text for kw in file_creation_keywords)

                    # Add tool usage guidance to system messages. Issue #116: it
                    # names only the tools attached to this request.
                    tool_guidance = legacy_tool_guidance(
                        {t["function"]["name"] for t in tools}, is_channel_query, is_file_request
                    )
                    if is_channel_query:
                        log.info(f"Detected channel query intent for user {user_id}")
                    if is_file_request:
                        log.info(f"Detected file creation intent for user {user_id}")
                    sys_msgs.append({"role": "system", "content": tool_guidance})
                    conversation_messages = sys_msgs + user_msgs
                else:
                    log.warning(f"enable_tools=True but get_available_tools() returned empty list")
            else:
                log.info(f"Tools disabled (enable_tools={tools_enabled}) for user {user_id}")

            # Make the LLM call. The last access check runs here, after the
            # web search await above (ops #180).
            if before_send is not None:
                _checked()
                kwargs["_before_retry"] = _checked
            kwargs["messages"] = conversation_messages
            resp = await self._acompletion_compat(**kwargs)

            # Process the response
            choice = resp["choices"][0]
            finish_reason = choice.get("finish_reason") or resp.get("finish_reason")

            # Check for safety blocks
            if finish_reason and str(finish_reason).lower() in {"content_filter", "safety"}:
                log.warning("LLM finish_reason blocked for user %s: %s", user_id, finish_reason)
                raise LLMBlockedError(finish_reason)

            message = choice.get("message", {})
            content = message.get("content") or ""
            tool_calls = message.get("tool_calls", [])

            # Log response structure for debugging
            log.info(f"Response for user {user_id}: content={'present' if content else 'empty'}, tool_calls={len(tool_calls) if tool_calls else 0}")

            # Handle tool calls if present
            if tool_calls:
                log.info(f"LLM requested {len(tool_calls)} tool calls for user {user_id}")
                tool_results = []

                for tool_call in tool_calls:
                    function = tool_call.get("function", {})
                    tool_name = function.get("name")
                    tool_args_str = function.get("arguments", "{}")

                    try:
                        # Parse arguments (JSON string from LLM)
                        tool_args = json.loads(tool_args_str)
                        log.info(f"Executing tool: {tool_name} with args: {list(tool_args.keys())}")

                        # Execute the tool, binding the requester identity for
                        # context-aware and authorization-gated tools
                        result = await execute_tool(
                            tool_name,
                            tool_args,
                            channel_id=channel_id,
                            guild_id=guild_id,
                            user_id=user_id,
                        )
                        tool_results.append(result)

                        log.info(f"Tool {tool_name} executed successfully")
                    except Exception as e:
                        log.error(f"Tool execution failed: {tool_name}: {e}", exc_info=True)
                        # Continue with other tools or return error to user
                        tool_results.append(f"Error: {safe_error_text(e)}")

                # Separate special request types from text results
                files = [r for r in tool_results if isinstance(r, FileGenerationRequest)]
                channel_searches = [r for r in tool_results if isinstance(r, ChannelSearchRequest)]
                report_requests = [r for r in tool_results if isinstance(r, ReportCreationRequest)]
                text_results = [str(r) for r in tool_results
                               if not isinstance(r, (FileGenerationRequest, ChannelSearchRequest, ReportCreationRequest))]

                # If we have text results from tools (like GitHub fetch), include them
                if text_results:
                    # Combine tool results with LLM's response
                    tool_info = "\n\n".join(text_results)
                    if content:
                        # If LLM provided commentary, combine it with tool results
                        final_text = f"{content.strip()}\n\n{tool_info}"
                    else:
                        # If LLM didn't provide text, use tool results directly
                        final_text = tool_info
                else:
                    final_text = content.strip() if content else ""

                # If we have special requests, return them with the text
                if files or channel_searches or report_requests:
                    # Return a tuple: (text_response, file_requests, channel_search_requests, report_requests)
                    text_response = final_text if final_text else ""
                    if files:
                        log.info(f"Returning {len(files)} file(s) with response")
                    if channel_searches:
                        log.info(f"Returning {len(channel_searches)} channel search request(s)")
                    if report_requests:
                        log.info(f"Returning {len(report_requests)} report creation request(s)")
                    return (text_response, files, channel_searches, report_requests)

                # If tools didn't generate special requests, return the combined text content
                final_content = final_text if final_text else "Tool execution completed."
            else:
                final_content = content.strip() if content else choice.get("text", "").strip()

            # Log the final response
            content_preview = final_content[:200] + "..." if len(final_content) > 200 else final_content
            log_interactions.info(
                "RESPONSE,%s,%s,%s,%d,%s,%s",
                user_display,
                scope_display,
                channel_display,
                len(final_content) if isinstance(final_content, str) else 0,
                finish_reason or "stop",
                json.dumps(content_preview) if isinstance(final_content, str) else "file_generation"
            )
            log_interactions.info("=" * 80)  # Separator between interactions

            return final_content

        except LLMBlockedError:
            raise
        except _BeforeSendFailed as hook_failed:
            raise hook_failed.error from None
        except Exception as e:
            # Inspect exception text for common provider safety blocks
            text = str(e).lower()
            if any(k in text for k in [
                "safety",
                "content filter",
                "blocked",
                "policy",
                "harm",
                "danger",
            ]):
                log.warning("LLM safety block for user %s: %s", user_id, e, exc_info=True)
                # Not the provider's text: the error may be shown (#142).
                raise LLMBlockedError(f"The provider blocked this request ({type(e).__name__}).")
            log.error("LLM request failed for user %s: %s", user_id, e, exc_info=True)
            raise

    async def chat_simple(
        self,
        system_prompt: str,
        user_message: str,
        model: str | None = None,
        max_tokens: int = 500,
        temperature: float = 0.3,
    ) -> str:
        """Simple one-shot chat for extraction/classification tasks.

        This is a lightweight method for quick LLM calls that don't need
        conversation history, tool support, or complex tracking.

        Args:
            system_prompt: System instructions
            user_message: User's input
            model: Model to use (default: gpt-4o-mini for speed/cost)
            max_tokens: Max tokens to generate
            temperature: Sampling temperature (lower = more deterministic)

        Returns:
            Assistant's response text
        """
        use_model = model or resolve("openai", "gpt-mini")

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        try:
            response = await self._acompletion_compat(
                model=use_model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            log.error("chat_simple failed: %s", e)
            raise
