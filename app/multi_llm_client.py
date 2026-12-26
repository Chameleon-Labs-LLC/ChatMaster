"""Multi-LLM client for handling requests to multiple providers simultaneously.

Manages separate LLMClient instances for each provider and coordinates
concurrent requests through the thread pool.
"""

import asyncio
import logging
import random
from typing import AsyncGenerator, Dict, List, Optional, Tuple

from app.config import LLMSettings
from app.llm_client import LLMClient, LLMBlockedError
from app.llm_pool import get_pool
from app.model_config import resolve_model_name
from app.model_registry import resolve

log = logging.getLogger("multi_llm")


class MultiLLMClient:
    """Manages multiple LLM provider clients for concurrent requests.

    Instantiates separate LLMClient instances for OpenAI, Anthropic, and Gemini,
    and provides methods to execute requests across multiple models simultaneously.
    """

    def __init__(self, settings: LLMSettings):
        """Initialize multi-LLM client with per-provider clients.

        Args:
            settings: LLM configuration settings
        """
        self.settings = settings
        self.clients: Dict[str, LLMClient] = {}

        # Create client for OpenAI if API key present
        if settings.openai_api_key:
            openai_settings = LLMSettings(
                model=resolve("openai", "gpt"),  # Default, will be overridden per request
                openai_api_key=settings.openai_api_key,
                timeout_s=settings.timeout_s,
                max_tokens=settings.max_tokens,
                system_prompt=settings.system_prompt,
            )
            self.clients["openai"] = LLMClient(openai_settings)
            log.info("Initialized OpenAI client for multi-LLM")

        # Create client for Anthropic if API key present
        if settings.anthropic_api_key:
            anthropic_settings = LLMSettings(
                model=resolve("anthropic", "sonnet"),  # Default
                anthropic_api_key=settings.anthropic_api_key,
                timeout_s=settings.timeout_s,
                max_tokens=settings.max_tokens,
                system_prompt=settings.system_prompt,
            )
            self.clients["anthropic"] = LLMClient(anthropic_settings)
            log.info("Initialized Anthropic client for multi-LLM")

        # Create client for Gemini if API key present
        if settings.gemini_api_key:
            gemini_settings = LLMSettings(
                model=resolve("gemini", "flash"),  # Default
                gemini_api_key=settings.gemini_api_key,
                timeout_s=settings.timeout_s,
                max_tokens=settings.max_tokens,
                system_prompt=settings.system_prompt,
            )
            self.clients["gemini"] = LLMClient(gemini_settings)
            log.info("Initialized Gemini client for multi-LLM")

        if not self.clients:
            log.warning("No LLM providers configured for multi-LLM client")

    async def complete_multi(
        self,
        models_config: List[Dict[str, str]],
        user_id: int,
        messages: List[Dict[str, str]],
        temperature: float = 0.6,
        max_tokens: Optional[int] = None,
        system_extras: Optional[List[str]] = None,
        system_prompt_override: Optional[str] = None,
        username: Optional[str] = None,
        scope_name: Optional[str] = None,
        channel_name: Optional[str] = None,
        selected_aliases: Optional[List[str]] = None,
    ) -> AsyncGenerator[Tuple[str, Optional[str], Optional[str]], None]:
        """Execute LLM requests across multiple models and yield responses.

        Args:
            models_config: List of model configs: [{"provider": "openai", "model": "gpt-5", "alias": "GPT5"}, ...]
            user_id: User ID for logging/tracking
            messages: Conversation history
            temperature: Sampling temperature
            max_tokens: Max tokens to generate
            system_extras: Additional system messages
            system_prompt_override: Override system prompt
            username: Optional username for logging
            scope_name: Optional scope name for logging
            channel_name: Optional channel name for logging
            selected_aliases: Optional list of aliases to filter models (randomize order if None)

        Yields:
            Tuple of (alias, response, error):
                - alias: Model alias from config
                - response: Model response text (None on error)
                - error: Error message (None on success)
        """
        # Filter models based on selected aliases (if provided)
        if selected_aliases:
            filtered_models = [
                m for m in models_config
                if m.get("alias", "").lower() in [a.lower() for a in selected_aliases]
            ]
            if not filtered_models:
                log.warning(f"No models matched selected aliases: {selected_aliases}")
                return
            models_to_use = filtered_models
        else:
            models_to_use = models_config.copy()

        # Randomize order if no selection specified
        if not selected_aliases:
            random.shuffle(models_to_use)

        # Execute requests sequentially (one at a time)
        for model_config in models_to_use:
            provider = model_config.get("provider", "").lower()
            if provider == "google":
                provider = "gemini"  # clients dict is keyed by litellm/registry name
            # Resolve family refs ("anthropic/opus") and aliases to concrete IDs
            model = resolve_model_name(model_config.get("model", ""))
            alias = model_config.get("alias", model)

            if not provider or not model:
                log.warning(f"Invalid model config: {model_config}")
                yield (alias, None, "Invalid model configuration")
                continue

            # Check if we have a client for this provider
            if provider not in self.clients:
                log.warning(f"No client available for provider: {provider}")
                yield (alias, None, f"Provider '{provider}' not configured")
                continue

            # Get the client
            client = self.clients[provider]

            # Update client's model for this request
            old_model = client._model
            client._model = model

            try:
                # Execute LLM request through thread pool
                pool = get_pool()

                # Create sync wrapper for async complete method
                async def _call_llm():
                    return await client.complete(
                        user_id=user_id,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        system_extras=system_extras,
                        system_prompt_override=system_prompt_override,
                        username=username,
                        scope_name=scope_name,
                        channel_name=channel_name,
                    )

                # Execute through pool
                response = await _call_llm()

                log.info(f"Multi-LLM response from {alias} ({provider}/{model}): {len(response)} chars")
                yield (alias, response, None)

            except LLMBlockedError as e:
                log.warning(f"LLM blocked for {alias}: {e}")
                yield (alias, None, f"Content policy violation: {e}")
            except Exception as e:
                log.error(f"Error with {alias} ({provider}/{model}): {e}", exc_info=True)
                yield (alias, None, f"Error ({type(e).__name__})")
            finally:
                # Restore original model
                client._model = old_model
