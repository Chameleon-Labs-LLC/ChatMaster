"""Exceptions whose text is safe to show in Discord.

A reply that catches an exception names only its type (see
``_error_reply`` in ``app/discord_client.py``): a provider, git or storage
error can carry part of a key, a URL with a token or a server path, and the
bot bridge posts replies in the channel (#142). An exception whose message
we wrote ourselves, holding no third-party error text, subclasses
``UserFacingError`` so its reply may show the message.
"""


class UserFacingError(Exception):
    """An error whose message we wrote and that holds no exception detail."""


def safe_error_text(exc: BaseException) -> str:
    """Text for an error that may be shown, directly or by the model.

    A ``UserFacingError`` keeps its message. Any other exception gives only
    its type: a tool result goes back to the model, and the model can repeat
    it in a channel reply (#142 review)."""
    if isinstance(exc, UserFacingError):
        return str(exc)
    return f"{type(exc).__name__} (details are in the bot log)"
