"""Multi-LLM pool manager for orchestrating conversations between multiple AI personalities."""

from __future__ import annotations
import asyncio
import logging
import random
from typing import Any, Dict, List, Optional
from dataclasses import dataclass

from app.config import LLMSettings
from app.llm_client import LLMClient
from app.model_config import resolve_model_name, safe_model_override
from app.storage import Storage

log = logging.getLogger("multi_llm")


@dataclass
class PersonalityConfig:
    """Configuration for a single personality in a conversation."""
    id: int
    name: str
    system_prompt: str
    model_override: Optional[str] = None
    temperature: float = 0.7
    search_method: str = 'none'  # 'none', 'brave', 'perplexity', 'claude', 'gemini', 'openai'
    enable_search: bool = False


class MultiLLMPool:
    """Manages a pool of LLM clients for multi-personality conversations."""

    def __init__(self, settings: LLMSettings, storage: Storage):
        self.settings = settings
        self.storage = storage
        self.pool_size = settings.pool_size
        self._semaphore = asyncio.Semaphore(self.pool_size)
        self._base_client = LLMClient(settings)

    async def compress_context(
        self,
        messages: List[Dict[str, str]],
        num_personalities: int = 2,
        num_users: int = 1,
        max_summary_length: int = 500
    ) -> List[Dict[str, str]]:
        """Compress conversation context using LLM summarization.

        Args:
            messages: List of message dicts with 'role' and 'content'
            num_personalities: Number of AI personalities in the conversation
            num_users: Number of human users participating
            max_summary_length: Maximum length of summary in characters

        Returns:
            Compressed message list with summary as first user message
        """
        # Calculate messages to keep based on active participants
        # Minimum: all personalities + users + safety margin
        min_messages = num_personalities + num_users + 2

        # Cap at configured maximum
        max_messages = self.settings.max_context_messages
        messages_to_keep = min(max_messages, min_messages)

        if len(messages) <= messages_to_keep:
            return messages

        # Keep the calculated number of recent messages
        to_summarize = messages[:-messages_to_keep]
        recent = messages[-messages_to_keep:]

        # Build summary prompt
        conversation_text = "\n".join([
            f"{msg['role']}: {msg['content']}"
            for msg in to_summarize
        ])

        summary_prompt = f"""Summarize this conversation history concisely in {max_summary_length} characters or less:

{conversation_text}

Provide a brief summary that captures the key points and context."""

        try:
            # Use base client to generate summary
            result = await self._base_client.complete(
                user_id=0,
                messages=[{"role": "user", "content": summary_prompt}],
                temperature=0.3,
                max_tokens=200,
                system_prompt_override="You are a helpful assistant that summarizes conversations concisely.",
                enable_tools=False,
            )

            # Handle tuple returns (when tools are used, complete() returns a tuple)
            summary = result[0] if isinstance(result, tuple) else result

            # Return compressed context
            return [
                {"role": "user", "content": f"[Previous conversation summary: {summary}]"}
            ] + recent

        except Exception as e:
            log.error(f"Context compression failed: {e}", exc_info=True)
            # Fallback: keep enough recent messages for all participants
            return recent

    async def _get_personality_client(
        self,
        personality: PersonalityConfig
    ) -> LLMClient:
        """Get or create an LLM client for a specific personality.

        Args:
            personality: Personality configuration

        Returns:
            Configured LLM client
        """
        # Create a new settings instance with personality overrides
        settings = self.settings
        # Moderator-set: only providers ChatMaster supports (see is_allowed_model_override)
        model_override = safe_model_override(personality.model_override)
        if model_override:
            # Create a copy with model override, resolving aliases first
            import copy
            settings = copy.copy(self.settings)
            settings.model = resolve_model_name(model_override)

        return LLMClient(settings)

    async def get_response(
        self,
        personality: PersonalityConfig,
        messages: List[Dict[str, str]],
        user_id: int,
        username: str,
        channel_name: str
    ) -> str:
        """Get a response from a specific personality with rate limiting.

        Args:
            personality: Personality configuration
            messages: Conversation history
            user_id: Discord user ID (for logging)
            username: Discord username (for logging)
            channel_name: Channel name (for logging)

        Returns:
            LLM response text
        """
        async with self._semaphore:
            client = await self._get_personality_client(personality)
            result = await client.complete(
                user_id=user_id,
                messages=messages,
                temperature=personality.temperature,
                system_prompt_override=personality.system_prompt,
                username=username,
                channel_name=channel_name,
                search_method=personality.search_method,
                enable_search=personality.enable_search,
                # The legacy tool list is the repository tools, and no read
                # made here is tracked as a restricted-repository mark, so a
                # private repository read could reach moderators' /llm
                # history (#42). Rounds keep only the text anyway. This
                # overrides the personality's Tools setting for rounds.
                enable_tools=False,
            )
            # Handle tuple returns (when tools are used, complete() returns
            # a tuple of (text, files, searches, reports) — multi-LLM
            # conversations only need the text portion)
            if isinstance(result, tuple):
                return result[0] if result[0] else ""
            return result

    async def orchestrate_conversation_round(
        self,
        channel_id: int,
        personalities: List[PersonalityConfig],
        messages: List[Dict[str, str]],
        user_id: int,
        username: str,
        channel_name: str,
        compression_threshold: int = 10,
        on_response: Optional[callable] = None,
        conversation_id: str | None = None
    ) -> List[Tuple[str, str]]:
        """Orchestrate one round of conversation between personalities.

        Args:
            channel_id: Discord channel ID
            personalities: List of personality configs in response order
            messages: Current conversation history
            user_id: User who started the conversation
            username: Username for logging
            channel_name: Channel name for logging
            compression_threshold: Number of messages before compression (uses config default if None)
            on_response: Optional callback(personality_name, response_text) called after each response

        Returns:
            List of (personality_name, response_text) tuples
        """
        threshold = compression_threshold or self.settings.context_compression_threshold
        responses = []

        # Compress context if needed
        if len(messages) >= threshold:
            log.info(f"Compressing context for channel {channel_id} ({len(messages)} messages)")

            # Get number of active users from conversation state
            state = await self.storage.get_conversation_state(channel_id)
            num_users = len(state.get('active_user_ids', [])) if state else 1

            messages = await self.compress_context(
                messages,
                num_personalities=len(personalities),
                num_users=num_users
            )
            log.info(f"Compressed context: keeping {len(messages)} messages for {len(personalities)} personalities and {num_users} users")

        # Build context with personality names as usernames
        current_messages = messages.copy()

        for personality in personalities:
            # Random delay between 2-5 seconds
            delay = random.uniform(2.0, 5.0)

            # Simulate human typing: show typing indicator intermittently during delay
            # Call callback with None to trigger typing indicator
            if on_response:
                await on_response(None, None)  # Signal to start typing

            # Sleep in small chunks to simulate intermittent typing
            elapsed = 0.0
            chunk_size = 0.5  # 500ms chunks
            while elapsed < delay:
                sleep_time = min(chunk_size, delay - elapsed)
                await asyncio.sleep(sleep_time)
                elapsed += sleep_time

                # Randomly restart typing indicator (simulates pauses in typing)
                if random.random() < 0.3 and on_response:  # 30% chance per chunk
                    await on_response(None, None)  # Restart typing

            try:
                # Get response from this personality
                log.info(f"Getting response from {personality.name} for channel {channel_id}")
                response = await self.get_response(
                    personality=personality,
                    messages=current_messages,
                    user_id=user_id,
                    username=f"{personality.name} (AI)",
                    channel_name=channel_name
                )

                # Add this response to the conversation context as a user-role
                # transcript line: Anthropic rejects request histories that end
                # with an assistant message ("assistant message prefill"), and
                # from the next speaker's perspective this is another
                # participant's turn anyway. The name prefix keeps attribution.
                current_messages.append({
                    "role": "user",
                    "content": f"{personality.name}: {response}"
                })

                responses.append((personality.name, response))

                # Call callback if provided
                if on_response:
                    await on_response(personality.name, response)

                log.info(f"{personality.name} responded in channel {channel_id}")

            except Exception as e:
                log.error(f"Error getting response from {personality.name}: {e}", exc_info=True)
                # Continue with other personalities even if one fails
                continue

        return responses


class ConversationOrchestrator:
    """Orchestrates multi-round conversations in Discord channels."""

    def __init__(self, pool: MultiLLMPool, storage: Storage):
        self.pool = pool
        self.storage = storage
        self._active_conversations: Dict[int, asyncio.Task] = {}
        # Message queues for user interjections: {channel_id: asyncio.Queue}
        self._message_queues: Dict[int, asyncio.Queue] = {}
        # Extra rounds granted via continue_conversation: {channel_id: count}
        self._extra_rounds: Dict[int, int] = {}
        # The starter session's live restricted-repository mark set, by
        # channel (ops #169): an interjection from a marked session adds its
        # marks here, so the round replies stored under that session carry
        # them.
        self._conversation_marks: Dict[int, set] = {}

    async def load_personalities(
        self,
        personality_names: List[str],
        guild_id: Optional[int] = None
    ) -> List[PersonalityConfig]:
        """Load personality configurations by name.

        Args:
            personality_names: List of personality names to load
            guild_id: Optional guild ID for guild-specific personalities

        Returns:
            List of PersonalityConfig objects
        """
        personalities = []
        for name in personality_names:
            profile = await self.storage.get_personality_by_name(name, guild_id=guild_id)
            if profile:
                pid, pname, description, system_prompt, model_override, temperature, search_method, enable_search, enable_tools, _, _ = profile
                personalities.append(PersonalityConfig(
                    id=pid,
                    name=pname,
                    system_prompt=system_prompt,
                    model_override=model_override,
                    temperature=temperature,
                    search_method=search_method or 'none',
                    enable_search=bool(enable_search)
                ))
            else:
                log.warning(f"Personality '{name}' not found")
        return personalities

    async def queue_user_message(
        self,
        channel_id: int,
        user_id: int,
        username: str,
        message: str,
        marks: Optional[set] = None,
    ) -> bool:
        """Queue a user message to be injected into an active conversation.

        Args:
            channel_id: Discord channel ID
            user_id: User ID
            username: Username
            message: Message content
            marks: The interjecting member's restricted-repository marks
                (#42). Their text may quote a private answer, so the
                conversation's stored replies take these marks (ops #169).

        Returns:
            True if queued successfully, False if no active conversation
        """
        if channel_id not in self._message_queues:
            return False

        # Add user to conversation participants
        await self.storage.add_user_to_conversation(channel_id, user_id)

        # Re-read after the await: the conversation may have ended or been
        # replaced meanwhile. The marks go to the conversation that receives
        # the message, and only once it is accepted (ops #169).
        queue = self._message_queues.get(channel_id)
        if queue is None:
            return False
        if marks:
            self._conversation_marks.setdefault(channel_id, set()).update(marks)

        # Queue the message (non-blocking)
        await queue.put({
            'user_id': user_id,
            'username': username,
            'content': message
        })

        log.info(f"Queued user message from {username} in channel {channel_id}")
        return True

    async def start_conversation(
        self,
        channel_id: int,
        mentioned_personalities: List[str],
        initial_message: str,
        user_id: int,
        username: str,
        channel_name: str,
        guild_id: Optional[int] = None,
        on_response: Optional[callable] = None,
        conversation_id: str | None = None,
        marks: Optional[set] = None,
    ) -> None:
        """Start a new multi-LLM conversation.

        Args:
            channel_id: Discord channel ID
            mentioned_personalities: List of personality names mentioned
            initial_message: Initial user message
            user_id: User who started the conversation
            username: Username
            channel_name: Channel name
            guild_id: Optional guild ID for guild-specific personalities
            on_response: Optional callback(personality_name, response_text)
            conversation_id: Unique ID for isolated conversation track
            marks: The starting session's live restricted-repository mark set
                (kept by reference); interjections add their marks to it.
        """
        # Stop any active conversation in this channel
        await self.stop_conversation(channel_id)

        # Get conversation settings
        settings = await self.storage.get_conversation_settings(channel_id)
        max_rounds = settings.get('max_rounds', 3) if settings else 3
        compression_threshold = settings.get('compression_threshold', 10) if settings else 10

        # Load personalities
        if mentioned_personalities:
            # Use mentioned personalities in order
            personalities = await self.load_personalities(mentioned_personalities, guild_id=guild_id)
        else:
            # Dynamic mode: check if channel has configured personalities
            channel_config = await self.storage.get_multi_llm_config(channel_id)
            if channel_config:
                # Use personalities from channel config (by alias)
                personality_names = [m.get('alias') for m in channel_config if m.get('alias')]
                if personality_names:
                    log.info(f"Using configured personalities for channel {channel_id}: {personality_names}")
                    personalities = await self.load_personalities(personality_names, guild_id=guild_id)
                else:
                    log.warning(f"Multi-LLM channel {channel_id} has no personalities configured")
                    return
            else:
                # No channel config: load all available personalities and select randomly
                all_profiles = await self.storage.list_personalities(guild_id=guild_id)
                if all_profiles:
                    # Randomly select 2-4 personalities
                    num_personalities = random.randint(2, min(4, len(all_profiles)))
                    selected = random.sample(all_profiles, num_personalities)
                    personality_names = [profile[1] for profile in selected]
                    personalities = await self.load_personalities(personality_names, guild_id=guild_id)
                else:
                    log.warning(f"No personalities available for channel {channel_id}")
                    return

        if not personalities:
            log.warning(f"No valid personalities found for channel {channel_id}")
            return

        # Initialize conversation state
        await self.storage.start_multi_llm_conversation(
            channel_id=channel_id,
            mentioned_personalities=[p.name for p in personalities],
            started_by=user_id,
            max_rounds=max_rounds
        )

        # Create message queue for this conversation
        self._message_queues[channel_id] = asyncio.Queue()
        self._conversation_marks[channel_id] = marks if marks is not None else set()

        # Start conversation task
        task = asyncio.create_task(self._conversation_loop(
            channel_id=channel_id,
            personalities=personalities,
            initial_message=initial_message,
            user_id=user_id,
            username=username,
            channel_name=channel_name,
            max_rounds=max_rounds,
            compression_threshold=compression_threshold,
            on_response=on_response,
            conversation_id=conversation_id
        ))
        self._active_conversations[channel_id] = task

    async def _conversation_loop(
        self,
        channel_id: int,
        personalities: List[PersonalityConfig],
        initial_message: str,
        user_id: int,
        username: str,
        channel_name: str,
        max_rounds: int,
        compression_threshold: int,
        on_response: Optional[callable],
        conversation_id: str | None = None
    ) -> None:
        """Internal conversation loop that runs rounds until max_rounds or stop.

        This runs in a background task and can be stopped via stop_conversation().
        """
        total_rounds = max_rounds
        try:
            messages = [{"role": "user", "content": f"{username}: {initial_message}"}]

            round_num = 0
            while round_num < max_rounds + self._extra_rounds.get(channel_id, 0):
                total_rounds = max_rounds + self._extra_rounds.get(channel_id, 0)
                # Check if conversation is still active
                state = await self.storage.get_conversation_state(channel_id)
                if not state or not state['active']:
                    log.info(f"Conversation in channel {channel_id} stopped at round {round_num}")
                    break

                # Process any queued user messages before starting the round
                if channel_id in self._message_queues:
                    while not self._message_queues[channel_id].empty():
                        try:
                            user_msg = self._message_queues[channel_id].get_nowait()
                            messages.append({
                                "role": "user",
                                "content": f"{user_msg['username']}: {user_msg['content']}"
                            })
                            log.info(f"Injected queued message from {user_msg['username']} in channel {channel_id}")
                        except asyncio.QueueEmpty:
                            break

                log.info(f"Starting round {round_num + 1}/{total_rounds} in channel {channel_id}")

                # Run one round
                responses = await self.pool.orchestrate_conversation_round(
                    channel_id=channel_id,
                    personalities=personalities,
                    messages=messages,
                    user_id=user_id,
                    username=username,
                    channel_name=channel_name,
                    compression_threshold=compression_threshold,
                    on_response=on_response,
                    conversation_id=conversation_id
                )

                # Add responses to message history as user-role transcript
                # lines — a trailing assistant message would make the next
                # round's Anthropic request fail with "assistant message
                # prefill" (issue #97 logs).
                for personality_name, response in responses:
                    messages.append({
                        "role": "user",
                        "content": f"{personality_name}: {response}"
                    })

                # Update conversation round
                await self.storage.update_conversation_round(channel_id)
                round_num += 1

            # Conversation completed naturally
            log.info(f"Conversation in channel {channel_id} completed after {round_num} rounds")
            await self.storage.stop_multi_llm_conversation(channel_id)

            # Send continuation notice to Discord
            if on_response:
                continuation_notice = (
                    f"💬 **Conversation Complete** ({round_num} rounds)\n\n"
                    f"✨ Want more? Use `/multi_llm continue` while a conversation is running, "
                    f"or mention the personalities again to start a new one.\n"
                    f"📥 Use `/chat_export` to download the full conversation history."
                )
                # Send as a special message (callback expects personality_name, response_text)
                # We'll use a marker to distinguish this from personality responses
                try:
                    await on_response("_system_notice", continuation_notice)
                except Exception as e:
                    log.error(f"Failed to send continuation notice: {e}")

        except Exception as e:
            log.error(f"Error in conversation loop for channel {channel_id}: {e}", exc_info=True)
            await self.storage.stop_multi_llm_conversation(channel_id)

        finally:
            # Clean up task reference
            if channel_id in self._active_conversations:
                del self._active_conversations[channel_id]
            # Clean up message queue
            if channel_id in self._message_queues:
                del self._message_queues[channel_id]
            # Clean up any continuation grants
            self._extra_rounds.pop(channel_id, None)
            self._conversation_marks.pop(channel_id, None)

    async def continue_conversation(
        self,
        channel_id: int,
        additional_rounds: int = 3
    ) -> bool:
        """Continue an existing conversation for additional rounds.

        Args:
            channel_id: Discord channel ID
            additional_rounds: Number of additional rounds to run

        Returns:
            True if continued, False if no running conversation
        """
        state = await self.storage.get_conversation_state(channel_id)
        if not state or not state['active']:
            return False

        task = self._active_conversations.get(channel_id)
        if task is None or task.done():
            return False

        # Grant extra rounds; the running conversation loop re-reads this
        # before each round and keeps going until the new total is reached.
        self._extra_rounds[channel_id] = (
            self._extra_rounds.get(channel_id, 0) + max(1, int(additional_rounds))
        )
        log.info(
            f"Extended conversation in channel {channel_id} by {additional_rounds} rounds "
            f"(total extra: {self._extra_rounds[channel_id]})"
        )
        return True

    async def stop_conversation(self, channel_id: int) -> None:
        """Stop an active conversation in a channel.

        Args:
            channel_id: Discord channel ID
        """
        # Cancel the task if running
        if channel_id in self._active_conversations:
            task = self._active_conversations[channel_id]
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # Re-check before deleting (might have been removed by task completion)
            if channel_id in self._active_conversations:
                del self._active_conversations[channel_id]

        # Clean up message queue
        if channel_id in self._message_queues:
            del self._message_queues[channel_id]
        self._conversation_marks.pop(channel_id, None)

        # Clean up any continuation grants
        self._extra_rounds.pop(channel_id, None)

        # Update database state
        await self.storage.stop_multi_llm_conversation(channel_id)
        log.info(f"Stopped conversation in channel {channel_id}")
