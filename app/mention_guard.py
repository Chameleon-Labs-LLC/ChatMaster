"""Make sure the bot can never ping @everyone or @here.

Two layers, both installed once at startup by :func:`install`:

1. The client default (:data:`SAFE_ALLOWED_MENTIONS`) turns off ``@everyone``,
   ``@here`` and role pings for every message unless a call deliberately allows
   users or roles.
2. A guard around discord.py's payload builders. Every send, reply, edit,
   interaction response, followup, thread starter and webhook message in
   discord.py goes through ``handle_message_parameters`` or
   ``interaction_message_response_params``. The guard rewrites the payload
   they return so that:

   * ``allowed_mentions.parse`` never contains ``"everyone"``, even when a call
     passes ``AllowedMentions(everyone=True)``; a payload with no
     ``allowed_mentions`` (which Discord reads as "ping everything") gets one
     that allows user mentions only;
   * ``@everyone`` and ``@here`` in the text (message content, embed text,
     component text, poll text, thread names) get a zero-width space after the
     ``@``: they read the same, but Discord no longer parses them.

Either layer alone stops the ping; together they hold even if a future call
site forgets ``allowed_mentions`` or a bot permission changes.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import sys
from typing import Any

import discord

log = logging.getLogger(__name__)

ZWSP = "\u200b"

# "@everyone" / "@here" as Discord parses them. Case-insensitive so odd
# capitalisations are defused too. No word boundary on the right: Discord
# also parses "@everyone" when letters follow it.
_MASS_MENTION_RE = re.compile(r"@(?=(?:everyone|here))", re.IGNORECASE)

SAFE_ALLOWED_MENTIONS = discord.AllowedMentions(
    everyone=False, roles=False, users=True, replied_user=True
)

# Keys whose string values are identifiers or links, not text a reader sees.
_SKIP_KEYS = frozenset({
    "allowed_mentions", "attachments", "custom_id", "url", "proxy_url",
    "icon_url", "sticker_ids", "message_reference", "nonce", "id", "type",
    "applied_tags", "emoji", "media", "flags",
})

_PATCHED_ATTR = "__chatmaster_mention_guard__"
_TARGET_NAMES = ("handle_message_parameters", "interaction_message_response_params")


def neutralize_mass_mentions(text: Any) -> Any:
    """Return ``text`` with ``@everyone`` / ``@here`` broken by a zero-width space.

    Non-strings are returned unchanged. Already-neutralized text is unchanged,
    so the function is idempotent.
    """
    if not isinstance(text, str) or "@" not in text:
        return text
    return _MASS_MENTION_RE.sub("@" + ZWSP, text)


def _neutralize_tree(node: Any, counter: list[int]) -> Any:
    if isinstance(node, str):
        fixed = neutralize_mass_mentions(node)
        if fixed != node:
            counter[0] += 1
        return fixed
    if isinstance(node, list):
        return [_neutralize_tree(item, counter) for item in node]
    if isinstance(node, dict):
        return {
            key: (value if key in _SKIP_KEYS else _neutralize_tree(value, counter))
            for key, value in node.items()
        }
    return node


def _harden_allowed_mentions(message: dict) -> None:
    am = message.get("allowed_mentions")
    if not isinstance(am, dict):
        # Discord treats a missing allowed_mentions as "parse every mention".
        message["allowed_mentions"] = {"parse": ["users"], "replied_user": True}
        return
    parse = am.get("parse")
    if isinstance(parse, list) and "everyone" in parse:
        am["parse"] = [p for p in parse if p != "everyone"]


def _message_part(payload: dict) -> dict:
    """The part of a payload that is the message itself."""
    # Interaction callbacks nest the message under "data".
    if "type" in payload and isinstance(payload.get("data"), dict):
        return payload["data"]
    # Forum/media thread creation nests the starter message under "message".
    if isinstance(payload.get("message"), dict):
        return payload["message"]
    return payload


def harden_payload(payload: dict) -> int:
    """Harden a JSON message payload in place; return how many strings changed."""
    counter = [0]
    for key in list(payload.keys()):
        if key not in _SKIP_KEYS:
            payload[key] = _neutralize_tree(payload[key], counter)
    _harden_allowed_mentions(_message_part(payload))
    return counter[0]


def _harden_params(params: Any) -> Any:
    changed = 0
    if isinstance(getattr(params, "payload", None), dict):
        changed = harden_payload(params.payload)
    multipart = getattr(params, "multipart", None)
    if multipart:
        for part in multipart:
            if part.get("name") == "payload_json" and isinstance(part.get("value"), str):
                data = json.loads(part["value"])
                if isinstance(data, dict):
                    changed += harden_payload(data)
                    part["value"] = discord.utils._to_json(data)
    if changed:
        log.warning(
            "Mention guard: neutralized @everyone/@here in %d field(s) of an outgoing message",
            changed,
        )
    return params


def _wrap(original):
    if getattr(original, _PATCHED_ATTR, False):
        return original

    @functools.wraps(original)
    def guarded(*args, **kwargs):
        return _harden_params(original(*args, **kwargs))

    setattr(guarded, _PATCHED_ATTR, True)
    guarded.__wrapped_original__ = original  # type: ignore[attr-defined]
    return guarded


def install() -> None:
    """Patch every loaded discord.py module that builds message payloads.

    discord.py imports the builders by name into several modules, so each
    module's own reference is replaced. Safe to call more than once.
    """
    import discord.http  # noqa: F401  (make sure the modules are loaded)
    import discord.webhook.async_  # noqa: F401
    import discord.webhook.sync  # noqa: F401
    import discord.interactions  # noqa: F401

    originals: dict[str, Any] = {}
    for name in _TARGET_NAMES:
        for mod_name in ("discord.http", "discord.webhook.async_"):
            fn = getattr(sys.modules[mod_name], name, None)
            if fn is not None:
                originals[name] = getattr(fn, "__wrapped_original__", fn)
                break

    wrapped = {name: _wrap(fn) for name, fn in originals.items()}
    patched = 0
    for mod_name, module in list(sys.modules.items()):
        if module is None or not (mod_name == "discord" or mod_name.startswith("discord.")):
            continue
        for name, fn in wrapped.items():
            current = getattr(module, name, None)
            if current is None:
                continue
            if current is originals[name]:
                setattr(module, name, fn)
                patched += 1
    if not wrapped:
        log.error("Mention guard: discord.py payload builders not found; guard NOT installed")
    else:
        log.info("Mention guard installed (%d module references patched)", patched)


def is_installed() -> bool:
    import discord.http
    import discord.webhook.async_

    return bool(
        getattr(discord.http.handle_message_parameters, _PATCHED_ATTR, False)
        and getattr(discord.webhook.async_.interaction_message_response_params, _PATCHED_ATTR, False)
    )
