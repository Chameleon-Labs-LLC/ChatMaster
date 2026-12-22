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

   * ``allowed_mentions.parse`` never contains ``"everyone"`` or ``"roles"``,
     even when a call passes ``AllowedMentions(everyone=True, roles=True)``,
     so a large mentionable role cannot be mass-pinged either; an explicit
     list of role ids (``AllowedMentions(roles=[...])``) still works. A
     payload with no ``allowed_mentions`` (which Discord reads as "ping
     everything") gets one that allows user mentions only, unless it only
     changes message flags;
   * ``@everyone`` and ``@here`` in the text (message content, embed text,
     component text, poll text, thread names) get their ``@`` swapped for
     ``＠`` (U+FF20, fullwidth commercial at). That keeps the length the same,
     so a message filled to Discord's 2000-character limit still sends, and
     the text no longer looks like a mention. ``@`` inside a link
     (``http://`` or ``https://`` up to the next space) or after a letter,
     digit, ``/``, ``.`` or ``:`` (an email address) is left alone, so links
     keep working. The text rewrite is cosmetic; ``allowed_mentions`` is the
     control.

The client default and the payload guard are independent: either one alone
stops the ping. Inside the guard, the ``allowed_mentions`` rewrite is what
stops the ping; the text rewrite only removes the look of a mention.
Each rewrite is logged with the server, channel and user it was for.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import sys
from typing import Any

import discord

from app import cost_audit

log = logging.getLogger(__name__)

SAFE_AT = "\uff20"  # ＠, same length as "@", never parsed as a mention

# "@everyone" / "@here" as a mention, not inside a link or an email address.
# Case-insensitive so odd capitalisations look harmless too.
_MASS_MENTION_RE = re.compile(r"(?<![\w/.:])@(?=(?:everyone|here)\b)", re.IGNORECASE)
# A link, up to the next whitespace: rewriting an "@" in it would break it.
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# Mention types a call may never switch on by "parse" (ops #174, #175).
_BLOCKED_PARSE = ("everyone", "roles")

# A message part that only carries these keys changes flags (for example
# suppressing embeds) and sends no text: it gets no allowed_mentions, which
# Discord may refuse on another author's message (ops #175).
_FLAGS_ONLY_KEYS = frozenset({"flags", "tts"})

SAFE_ALLOWED_MENTIONS = discord.AllowedMentions(
    everyone=False, roles=False, users=True, replied_user=True
)

# Keys whose string values are identifiers or links, not text a reader sees.
_SKIP_KEYS = frozenset({
    "allowed_mentions", "attachments", "custom_id", "url", "proxy_url",
    "icon_url", "avatar_url", "sticker_ids", "message_reference", "nonce", "id", "type",
    "applied_tags", "emoji", "media", "flags",
})

# discord.py modules that build message payloads, besides discord.http.
_BUILDER_MODULES = ("discord.http", "discord.webhook.async_")

_PATCHED_ATTR = "__chatmaster_mention_guard__"
_TARGET_NAMES = ("handle_message_parameters", "interaction_message_response_params")


def neutralize_mass_mentions(text: Any) -> Any:
    """Return ``text`` with the ``@`` of ``@everyone`` / ``@here`` made harmless.

    The length never changes. Non-strings are returned unchanged, and the
    function is idempotent.
    """
    if not isinstance(text, str) or "@" not in text:
        return text
    out = []
    pos = 0
    for url in _URL_RE.finditer(text):
        out.append(_MASS_MENTION_RE.sub(SAFE_AT, text[pos:url.start()]))
        out.append(url.group(0))
        pos = url.end()
    out.append(_MASS_MENTION_RE.sub(SAFE_AT, text[pos:]))
    return "".join(out)


def _neutralize_tree(node: Any, counter: list[int]) -> Any:
    if isinstance(node, str):
        fixed = neutralize_mass_mentions(node)
        if fixed != node:
            counter[0] += 1
        return fixed
    if isinstance(node, list):
        return [_neutralize_tree(item, counter) for item in node]
    if isinstance(node, dict):
        # A select option's "value" is what Discord sends back on the
        # interaction, so it is an identifier. An embed field's "value" (no
        # "label") is text a reader sees.
        is_select_option = "label" in node and "value" in node
        return {
            key: (
                value
                if key in _SKIP_KEYS or (is_select_option and key == "value")
                else _neutralize_tree(value, counter)
            )
            for key, value in node.items()
        }
    return node


def _harden_allowed_mentions(message: dict) -> bool:
    """Take "everyone" and "roles" out of allowed_mentions.parse; True if a
    call had asked for either."""
    am = message.get("allowed_mentions")
    if not isinstance(am, dict):
        if message and set(message) <= _FLAGS_ONLY_KEYS:
            return False
        # Discord treats a missing allowed_mentions as "parse every mention".
        message["allowed_mentions"] = {"parse": ["users"], "replied_user": True}
        return False
    parse = am.get("parse")
    if isinstance(parse, list) and any(p in parse for p in _BLOCKED_PARSE):
        am["parse"] = [p for p in parse if p not in _BLOCKED_PARSE]
        return True
    return False


def _message_part(payload: dict) -> dict:
    """The part of a payload that is the message itself."""
    # Interaction callbacks nest the message under "data".
    if "type" in payload and isinstance(payload.get("data"), dict):
        return payload["data"]
    # Forum/media thread creation nests the starter message under "message".
    if isinstance(payload.get("message"), dict):
        return payload["message"]
    return payload


def harden_payload(payload: dict) -> tuple[int, bool]:
    """Harden a JSON message payload in place.

    Returns how many strings changed, and whether ``everyone`` had been
    allowed in ``allowed_mentions``. The ``allowed_mentions`` rewrite runs
    first, so it holds even if the text rewrite fails.
    """
    stripped = _harden_allowed_mentions(_message_part(payload))
    counter = [0]
    for key in list(payload.keys()):
        if key not in _SKIP_KEYS:
            payload[key] = _neutralize_tree(payload[key], counter)
    return counter[0], stripped


def _scope_text() -> str:
    try:
        scope = cost_audit.current_scope()
        return f"guild={scope.scope_id} channel={scope.channel_id} user={scope.user_id} feature={scope.feature}"
    except Exception:  # pragma: no cover - logging must never break a send
        return "scope unknown"


def _harden_one(payload: dict) -> tuple[int, bool]:
    try:
        return harden_payload(payload)
    except Exception:
        # Never block a send over the guard itself; the client default still
        # keeps @everyone off. Make sure allowed_mentions is safe, then go on.
        log.exception("Mention guard failed on a payload; sending with allowed_mentions hardened only")
        try:
            return 0, _harden_allowed_mentions(_message_part(payload))
        except Exception:
            log.exception("Mention guard could not harden allowed_mentions")
            return 0, False


def _harden_params(params: Any) -> Any:
    changed, stripped = 0, False
    if isinstance(getattr(params, "payload", None), dict):
        changed, stripped = _harden_one(params.payload)
    multipart = getattr(params, "multipart", None)
    if multipart:
        for part in multipart:
            if part.get("name") != "payload_json" or not isinstance(part.get("value"), str):
                continue
            try:
                data = json.loads(part["value"])
            except ValueError:
                log.exception("Mention guard could not read a multipart payload")
                continue
            if isinstance(data, dict):
                n, s = _harden_one(data)
                changed, stripped = changed + n, stripped or s
                part["value"] = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
    if stripped:
        log.warning(
            "Mention guard: blocked a message that allowed @everyone/@here or role pings (%s)",
            _scope_text(),
        )
    if changed:
        log.warning(
            "Mention guard: defused @everyone/@here in %d field(s) of an outgoing message (%s)",
            changed, _scope_text(),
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


def _load_discord_modules() -> None:
    import discord.http  # noqa: F401  (make sure the modules are loaded)
    import discord.interactions  # noqa: F401
    import discord.webhook.async_  # noqa: F401
    import discord.webhook.sync  # noqa: F401


def _discord_modules():
    for mod_name, module in list(sys.modules.items()):
        if module is not None and (mod_name == "discord" or mod_name.startswith("discord.")):
            yield mod_name, module


def install() -> bool:
    """Patch every loaded discord.py module that builds message payloads.

    discord.py imports the builders by name into several modules, so each
    module's own reference is replaced. Safe to call more than once. Returns
    :func:`is_installed`, and logs CRITICAL when the guard is incomplete (for
    example after a discord.py upgrade renames a builder); the client default
    still keeps @everyone off in that case.
    """
    _load_discord_modules()
    originals: dict[str, Any] = {}
    for name in _TARGET_NAMES:
        for mod_name in _BUILDER_MODULES:
            fn = getattr(sys.modules[mod_name], name, None)
            if fn is not None:
                originals[name] = getattr(fn, "__wrapped_original__", fn)
                break

    wrapped = {name: _wrap(fn) for name, fn in originals.items()}
    patched = 0
    for _mod_name, module in _discord_modules():
        for name, fn in wrapped.items():
            if getattr(module, name, None) is originals[name]:
                setattr(module, name, fn)
                patched += 1
    ok = is_installed()
    if ok:
        log.info("Mention guard installed (%d module references patched)", patched)
    else:
        log.critical(
            "Mention guard is INCOMPLETE (builders found: %s, unpatched: %s). "
            "Only the client-wide AllowedMentions default is protecting against @everyone pings.",
            sorted(originals), unpatched_references(),
        )
    return ok


def unpatched_references() -> list[str]:
    """Every discord.py module attribute that is a payload builder but not guarded."""
    _load_discord_modules()
    missing = []
    for mod_name, module in _discord_modules():
        for name in _TARGET_NAMES:
            fn = getattr(module, name, None)
            if fn is not None and not getattr(fn, _PATCHED_ATTR, False):
                missing.append(f"{mod_name}.{name}")
    return missing


def is_installed() -> bool:
    """True when both builders exist and every reference to them is guarded."""
    _load_discord_modules()
    found = {
        name for name in _TARGET_NAMES
        if any(getattr(sys.modules[m], name, None) is not None for m in _BUILDER_MODULES)
    }
    return found == set(_TARGET_NAMES) and not unpatched_references()
