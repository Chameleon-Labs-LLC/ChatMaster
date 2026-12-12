"""Reporter consent step for public GitHub reports.

Builds the private message that shows the reporter exactly what would be posted
publicly, and the three-button view that records their choice.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
from typing import Literal, Optional

import discord

logger = logging.getLogger(__name__)

ConsentChoice = Literal["public", "private", "cancel", "timeout"]

DISCORD_MESSAGE_LIMIT = 2000
CONSENT_FILE_NAME = "public-report.md"
PUBLIC_WARNING = "This report will be posted PUBLICLY on GitHub, where anyone can read it."
IDENTITY_NOTE = "Your Discord name and this server's name are not included."
# A title is shown on one line; cap it so the header alone can never overflow.
_MAX_TITLE_CHARS = 200

_SURROGATES = re.compile("[\ud800-\udfff]")


def _strip_surrogates(text: str) -> str:
    """Drop surrogate code points, which the Discord API rejects."""
    return _SURROGATES.sub("", text)


_BACKTICK_RUN = re.compile("`{3,}")
# The posted issue title carries a category prefix ("[Suggestion] ").
_MAX_ISSUE_TITLE_CHARS = _MAX_TITLE_CHARS + 20
_NUMBER_PLACEHOLDER = "## Report #(assigned on filing)"
NUMBER_NOTE = "The report number is filled in when the issue is posted."


def _neutralise_fences(text: str) -> str:
    """Break up every run of three or more backticks (a zero-width space
    between each), so the text cannot close its code block."""
    return _BACKTICK_RUN.sub(lambda m: "\u200b".join(m.group(0)), text)


def public_report_title(title: str | None) -> str:
    """The one-line title a public issue carries: line breaks become spaces,
    surrogates are dropped, and it is capped at the length the consent
    message shows in full, so the reporter sees exactly what is posted. A
    title that is empty once normalised (only spaces or line breaks) is
    "Untitled Report"."""
    text = _strip_surrogates(title or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:_MAX_TITLE_CHARS].rstrip() or "Untitled Report"


def build_consent_message(
    *, title: str, category: str, public_body: str
) -> tuple[str, Optional[discord.File]]:
    """Return the consent text and, when it does not fit, the full-text file.

    ``title`` and ``public_body`` should be the issue's title and body as
    they will be posted (``BBSBot._ask_report_consent`` passes them so). A
    body whose report number is still a placeholder gets a one-line note."""
    title = _strip_surrogates(title or "").replace("\r", " ").replace("\n", " ").strip()
    if len(title) > _MAX_ISSUE_TITLE_CHARS:
        title = title[: _MAX_ISSUE_TITLE_CHARS - 1] + "\u2026"
    category = _strip_surrogates(category or "").replace("\r", " ").replace("\n", " ").strip()
    body = _strip_surrogates(public_body or "")

    number_note = f"{NUMBER_NOTE}\n" if _NUMBER_PLACEHOLDER in body else ""
    header = (
        f"{PUBLIC_WARNING}\n{IDENTITY_NOTE}\n{number_note}\n"
        f"Title: {title}\n"
        f"Category: {category}\n"
    )
    full = f"{header}Details:\n```\n{_neutralise_fences(body)}\n```"
    if len(full) <= DISCORD_MESSAGE_LIMIT:
        return full, None

    text = (
        f"{header}"
        f"The full public text is too long for this message. It is attached as "
        f"{CONSENT_FILE_NAME}, exactly as it would be posted."
    )
    data = io.BytesIO(body.encode("utf-8"))
    return text[:DISCORD_MESSAGE_LIMIT], discord.File(data, filename=CONSENT_FILE_NAME)


class ReportConsentView(discord.ui.View):
    """Three buttons asking the reporter where the report may be filed."""

    def __init__(self, *, owner_id: int, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.choice: Optional[ConsentChoice] = None
        self._done = asyncio.Event()

    async def wait_for_choice(self) -> ConsentChoice:
        await self._done.wait()
        assert self.choice is not None
        return self.choice

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message(
            "Only the person who made this report can use these buttons.",
            ephemeral=True,
        )
        return False

    async def _take(self, interaction: discord.Interaction, choice: ConsentChoice) -> None:
        if self.choice is not None:
            await interaction.response.send_message(
                "This choice was already made.", ephemeral=True
            )
            return
        self.choice = choice
        for child in self.children:
            child.disabled = True
        self._done.set()
        self.stop()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Post publicly", style=discord.ButtonStyle.primary)
    async def public_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._take(interaction, "public")

    @discord.ui.button(label="File privately", style=discord.ButtonStyle.secondary)
    async def private_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._take(interaction, "private")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._take(interaction, "cancel")

    async def on_timeout(self) -> None:
        if self.choice is None:
            self.choice = "timeout"
            for child in self.children:
                child.disabled = True
        self._done.set()
