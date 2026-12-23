"""Multi-LLM pool manager for orchestrating conversations between multiple AI personalities."""

from __future__ import annotations
import asyncio
import logging
import random
from typing import Any, Callable, Dict, List, Optional
from dataclasses import dataclass

from app.config import LLMSettings
from app.llm_client import LLMClient
from app.model_config import resolve_model_name, safe_model_override
from app import privacy_gate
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
        channel_name: str,
        system_extras: Optional[List[str]] = None,
    ) -> str:
        """Get a response from a specific personality with rate limiting.

        Args:
            personality: Personality configuration
            messages: Conversation history
            user_id: Discord user ID (for logging)
            username: Discord username (for logging)
            channel_name: Channel name (for logging)
            system_extras: Extra system text, such as which commands may be
                named here (PR 128)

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
                system_extras=system_extras or None,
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
        conversation_id: str | None = None,
        system_extras: Optional[List[str]] = None,
        reply_filter: Optional[Callable[[str], str]] = None,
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
            system_extras: Extra system text for every model call
            reply_filter: Applied to each reply before anything else reads
                it: the next speaker, the round history and on_response
                (PR 128: commands the starter can't use here)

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
                    channel_name=channel_name,
                    system_extras=system_extras,
                )
                if reply_filter is not None:
                    response = reply_filter(response)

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
        # One lock per channel, held from a start's stop through its
        # registration and around an interjection's hand-off, so two starts
        # never overlap and an interjection never lands in a conversation
        # that replaced the one it was sent to (#91). Never taken inside
        # the loop: a stop awaits the loop while holding it.
        self._channel_locks: Dict[int, asyncio.Lock] = {}
        # Loops in their closing round, which no longer take interjections
        # or extra rounds: {channel_id: task}.
        self._finishing: Dict[int, asyncio.Task] = {}

    def _lock(self, channel_id: int) -> asyncio.Lock:
        lock = self._channel_locks.get(channel_id)
        if lock is None:
            lock = self._channel_locks[channel_id] = asyncio.Lock()
        return lock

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
                (#42). Their text may quote a private answer, so the replies
                stored after a round reads it take these marks (ops #169).

        Returns:
            True if queued successfully, False if no active conversation
        """
        # The conversation this message was sent to, taken before waiting
        # for the lock: a start that replaces it while we wait must not
        # receive it (#91, PR 99 review).
        queue = self._message_queues.get(channel_id)
        if queue is None:
            return False
        async with self._lock(channel_id):
            if self._message_queues.get(channel_id) is not queue:
                return False

            if privacy_gate.deleted_since_turn(user_id):
                return False  # their id is not stored (PR 119 review)

            # Add user to conversation participants
            await self.storage.add_user_to_conversation(channel_id, user_id)

            if privacy_gate.deleted_since_turn(user_id):
                # Deleted their data while they were added: not queued. The
                # lock has been held since the queue check above, so the
                # registered conversation (closing or not) is the one they
                # wrote to: it is stopped whatever the row lists.
                await self._drop_deleted_participant_locked(
                    channel_id, user_id, instance=self._active_conversations.get(channel_id))
                return False

            # Re-check after the await: the conversation may have ended
            # meanwhile (a start or stop can't run while the lock is held,
            # but a loop's own ending can). Only the queue of the
            # conversation this message was sent to may take it (#91).
            # Checked with no await before the put, so a later delete stops
            # this conversation.
            if self._message_queues.get(channel_id) is not queue:
                return False

            # Queue the message (non-blocking). Its marks travel with it:
            # the loop that reads it applies them to its starter session's
            # set when a reply that read it is stored (ops #169, #91).
            queue.put_nowait({
                'user_id': user_id,
                'username': username,
                'content': message,
                'marks': set(marks) if marks else None,
                # Their deletion generation as of this turn: the loop that
                # reads the message joins them at it (ops #182 item 13).
                'gen': privacy_gate.turn_gen(user_id),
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
        system_extras: Optional[List[str]] = None,
        reply_filter: Optional[Callable[[str], str]] = None,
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
                (kept by reference); an interjection's marks are added to it
                just before the first reply that read the interjection is
                handed to on_response, which stores it (#91).
            system_extras, reply_filter: as for
                MultiLLMPool.orchestrate_conversation_round, for every round
                and the closing notice (PR 128)
        """
        async with self._lock(channel_id):
            if privacy_gate.deleted_since_turn(user_id):
                # The starter deleted their data before this start got the
                # lock: the conversation already running here is left alone,
                # and nothing starts (ops follow-up to PR 119).
                return
            # Stop any active conversation in this channel
            await self._stop_locked(channel_id)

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

            if privacy_gate.deleted_since_turn(user_id):
                # Deleted their data during the setup: their id is not
                # stored (PR 119 review).
                return

            # Initialize conversation state
            await self.storage.start_multi_llm_conversation(
                channel_id=channel_id,
                mentioned_personalities=[p.name for p in personalities],
                started_by=user_id,
                max_rounds=max_rounds
            )

            if privacy_gate.deleted_since_turn(user_id):
                # The starter deleted their data while the row above was
                # written: nothing starts from their words, and their id
                # comes off the row. Checked with no await before
                # registering, so a later delete finds it (PR 119 council).
                log.info(f"Not starting a conversation in channel {channel_id}: starter's data deleted")
                await self.storage.forget_conversation_member(channel_id, user_id)
                return

            # Create message queue for this conversation; the loop is bound to
            # this queue object, not to the channel (#91).
            queue: asyncio.Queue = asyncio.Queue()
            self._message_queues[channel_id] = queue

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
                conversation_id=conversation_id,
                marks=marks,
                queue=queue,
                system_extras=system_extras,
                reply_filter=reply_filter,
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
        conversation_id: str | None = None,
        marks: Optional[set] = None,
        queue: Optional[asyncio.Queue] = None,
        system_extras: Optional[List[str]] = None,
        reply_filter: Optional[Callable[[str], str]] = None,
    ) -> None:
        """Internal conversation loop that runs rounds until max_rounds or stop.

        This runs in a background task and can be stopped via stop_conversation().

        The loop is bound to its own conversation instance: ``queue`` is the
        queue registered for it (when None, the one registered for the
        channel when the loop starts). Once another conversation replaces it
        in the channel, the loop stops, and it never reads, cleans up or
        deactivates the newer conversation's state (#91).
        """
        my_queue = queue if queue is not None else self._message_queues.get(channel_id)
        me = asyncio.current_task()
        # This loop's turn holds every member whose words it reads: the
        # starter now, each interjector as their message is taken. A reply
        # written after any of them deleted their data is not handed on to
        # be sent or stored (ops #182 item 13).
        privacy_gate.join_turn(user_id)

        def owns() -> bool:
            return self._message_queues.get(channel_id) is my_queue

        # An interjection's marks wait here until a reply that read it is
        # stored: a round stopped before any reply leaves the starter's
        # session as it was (#91).
        pending_marks: set = set()

        async def respond(personality_name, response_text):
            if (
                pending_marks
                and marks is not None
                and personality_name not in (None, "_system_notice")
                and response_text
                and str(response_text).strip()
            ):
                # Applied before the reply is stored, which reads the set.
                marks.update(pending_marks)
                pending_marks.clear()
            if (personality_name not in (None, "_system_notice")
                    and privacy_gate.turn_member_deleted()):
                log.info(f"Dropping a multi-model reply in channel {channel_id}: "
                         "a member it read deleted their data")
                return
            if on_response:
                await on_response(personality_name, response_text)

        def drain_queue() -> int:
            """Move queued interjections into the transcript."""
            taken = 0
            if my_queue is None:
                return taken
            while True:
                try:
                    user_msg = my_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if user_msg.get('user_id'):
                    gen = user_msg.get('gen')
                    if gen is not None and privacy_gate.DELETE_GEN.get(
                            int(user_msg['user_id']), 0) != gen:
                        # Its author deleted their data while it waited:
                        # it is dropped, not sent to the models (ops #182).
                        log.info(f"Dropped a queued message deleted while it waited in channel {channel_id}")
                        continue
                    privacy_gate.join_turn(user_msg['user_id'], gen)
                if user_msg.get('marks'):
                    pending_marks.update(user_msg['marks'])
                messages.append({
                    "role": "user",
                    "content": f"{user_msg['username']}: {user_msg['content']}"
                })
                taken += 1
                log.info(f"Injected queued message from {user_msg['username']} in channel {channel_id}")
            return taken

        async def run_round() -> None:
            responses = await self.pool.orchestrate_conversation_round(
                channel_id=channel_id,
                personalities=personalities,
                messages=messages,
                user_id=user_id,
                username=username,
                channel_name=channel_name,
                compression_threshold=compression_threshold,
                on_response=respond,
                conversation_id=conversation_id,
                system_extras=system_extras,
                reply_filter=reply_filter,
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
            await self.storage.update_conversation_round(channel_id)

        total_rounds = max_rounds
        messages = [{"role": "user", "content": f"{username}: {initial_message}"}]
        try:
            round_num = 0
            stopped = False
            while round_num < max_rounds + self._extra_rounds.get(channel_id, 0):
                total_rounds = max_rounds + self._extra_rounds.get(channel_id, 0)
                if not owns():
                    log.info(f"Conversation in channel {channel_id} was replaced at round {round_num}")
                    stopped = True
                    break
                # Check if conversation is still active
                state = await self.storage.get_conversation_state(channel_id)
                if not state or not state['active']:
                    log.info(f"Conversation in channel {channel_id} stopped at round {round_num}")
                    stopped = True
                    break

                # Process any queued user messages before starting the round
                drain_queue()

                log.info(f"Starting round {round_num + 1}/{total_rounds} in channel {channel_id}")
                await run_round()
                round_num += 1

            if not stopped and owns():
                # Closing: take no more interjections or extra rounds, then
                # answer any interjection that arrived during the last
                # round, so an accepted message is never dropped (#91).
                self._finishing[channel_id] = me
                if my_queue is not None and self._message_queues.get(channel_id) is my_queue:
                    del self._message_queues[channel_id]
                if drain_queue():
                    log.info(f"Answering late interjections in channel {channel_id}")
                    await run_round()
                    round_num += 1

                # Conversation completed naturally
                log.info(f"Conversation in channel {channel_id} completed after {round_num} rounds")
                await self.storage.stop_multi_llm_conversation(channel_id)

                # Send continuation notice to Discord
                if on_response:
                    continuation_notice = (
                        f"💬 **Conversation Complete** ({round_num} rounds)\n\n"
                        f"✨ Want more? Use `/multi_llm continue` while a conversation is running.\n"
                        f"Or mention the personalities again to start a new one.\n"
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
            # Only this conversation's row: a newer one in the channel keeps
            # running (#91).
            if owns() or self._finishing.get(channel_id) is me:
                await self.storage.stop_multi_llm_conversation(channel_id)

        finally:
            # Clean up only this conversation's entries (#91).
            if self._active_conversations.get(channel_id) is me:
                del self._active_conversations[channel_id]
            if self._finishing.get(channel_id) is me:
                del self._finishing[channel_id]
            if owns():
                if my_queue is not None:
                    del self._message_queues[channel_id]
                # Clean up any continuation grants
                self._extra_rounds.pop(channel_id, None)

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
        if self._finishing.get(channel_id) is task:
            # Its last round has run; it no longer reads extra rounds.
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

    async def drop_deleted_participant(
        self, channel_id: int, user_id: int, instance: Any = None,
    ) -> None:
        """A member whose id was written to a channel's conversation while
        their /privacy delete ran: see _drop_deleted_participant_locked."""
        async with self._lock(channel_id):
            await self._drop_deleted_participant_locked(channel_id, user_id, instance=instance)

    async def _drop_deleted_participant_locked(
        self, channel_id: int, user_id: int, instance: Any = None,
    ) -> None:
        """Under the channel lock: the conversation the member wrote to
        (``instance``, the registered task they saw), or any running one
        that lists them, is stopped, a closing one included, before their id
        comes off the row. Otherwise the delete no longer finds it there:
        the row's list can lose them to a concurrent update. A conversation
        that replaced theirs and does not list them is left alone (PR 119
        council)."""
        current = self._active_conversations.get(channel_id)
        if current is not None and instance is not None and current is instance:
            await self._stop_locked(channel_id)
            log.info("Stopped a multi-model conversation on a data deletion")
        elif channel_id in self._active_conversations:
            try:
                state = await self.storage.get_conversation_state(channel_id)
            except Exception:
                state = None
            users = {str(u) for u in (state or {}).get('active_user_ids') or ()}
            if state is None or str(int(user_id)) in users or state.get('started_by') == int(user_id):
                await self._stop_locked(channel_id)
                log.info("Stopped a multi-model conversation on a data deletion")
        await self.storage.forget_conversation_member(channel_id, user_id)

    async def forget_member(self, member: int) -> None:
        """/privacy delete: stop every running conversation the member
        started or spoke in, so their words leave its transcript and queue
        (PR 119 council)."""
        member = int(member)
        failed = 0
        for channel_id in list(self._active_conversations):
            try:
                # Read and stop under the channel lock, so a replacement
                # conversation started meanwhile is never stopped for this
                # member (PR 119 council).
                async with self._lock(channel_id):
                    if channel_id not in self._active_conversations:
                        continue
                    try:
                        state = await self.storage.get_conversation_state(channel_id)
                    except Exception:
                        state = None
                    users = {str(u) for u in (state or {}).get('active_user_ids') or ()}
                    if not (state is None or str(member) in users
                            or state.get('started_by') == member):
                        continue
                    await self._stop_locked(channel_id)
                log.info("Stopped a multi-model conversation on a data deletion")
            except Exception:
                # The task is cancelled before the state write: keep going,
                # and fail the deletion at the end if one is still running
                # (PR 119 council).
                log.warning("Could not stop a multi-model conversation on a data deletion",
                            exc_info=True)
                task = self._active_conversations.pop(channel_id, None)
                self._message_queues.pop(channel_id, None)
                if task is not None and not task.done():
                    task.cancel()
                failed += 1
        if failed:
            raise RuntimeError(f"{failed} multi-model conversation(s) could not be stopped cleanly")

    async def stop_conversation(
        self, channel_id: int, started_by: Optional[int] = None
    ) -> bool:
        """Stop an active conversation in a channel.

        Args:
            channel_id: Discord channel ID
            started_by: When given (a non-moderator's stop), the conversation
                is stopped only if this user started the one registered once
                the lock is held, so a stop that waited behind a replacement
                start never cancels someone else's conversation (PR 99 review).

        Returns:
            False when ``started_by`` did not start the current conversation.
        """
        async with self._lock(channel_id):
            if started_by is not None:
                state = await self.storage.get_conversation_state(channel_id)
                if not state or state.get('started_by') != started_by:
                    return False
            await self._stop_locked(channel_id)
        return True

    async def _stop_locked(self, channel_id: int) -> None:
        """stop_conversation's work, for a caller that holds the channel's
        lock (asyncio.Lock is not re-entrant)."""
        # Unregister first, so the loop sees it was stopped and its cleanup
        # leaves the channel's entries alone.
        task = self._active_conversations.pop(channel_id, None)
        self._message_queues.pop(channel_id, None)
        self._extra_rounds.pop(channel_id, None)
        self._finishing.pop(channel_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                log.exception(f"Conversation task in channel {channel_id} failed while stopping")

        # Update database state
        await self.storage.stop_multi_llm_conversation(channel_id)
        log.info(f"Stopped conversation in channel {channel_id}")
