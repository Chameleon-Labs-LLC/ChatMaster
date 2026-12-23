"""Public channel note after a report is filed (issues #90, #48)."""
from unittest.mock import AsyncMock, MagicMock

import discord

from app.discord_client import BBSBot
from app.report_notes import format_public_report_note, repo_is_public

URL = "https://github.com/acme/widgets/issues/12"


def _note(**kw):
    args = dict(
        reporter_mention="<@1>",
        repo_name="Widgets",
        category="error",
        title="Crash on /help",
        report_id=7,
        github_url=URL,
        repo_is_public=False,
    )
    args.update(kw)
    return format_public_report_note(**args)


class TestFormatPublicReportNote:
    def test_private_repo_omits_link_and_title(self):
        note = _note(repo_is_public=False)
        assert note == "🐛 <@1> filed an error report #7 for **Widgets**"

    def test_note_without_reporter(self):
        note = _note(repo_is_public=True, name_reporter=False)
        assert "<@1>" not in note
        assert note.startswith("🐛 Filed an error report #7 for **Widgets**")
        assert URL in note

    def test_public_repo_includes_title_and_link(self):
        note = _note(repo_is_public=True)
        assert "<@1> filed an error report #7 for **Widgets**: *Crash on /help*" in note
        assert URL in note

    def test_no_title_or_link_without_issue(self):
        note = _note(github_url=None, repo_is_public=True)
        assert "🔗" not in note
        assert "Crash" not in note

    def test_category_phrase(self):
        assert "filed a suggestion #7" in _note(category="suggestion")
        assert "filed a report #7" in _note(category="other")

    def test_category_emoji(self):
        assert _note(category="suggestion").startswith("💡")
        assert _note(category="weird").startswith("📋")
        assert _note(category=None).startswith("📝")

    def test_title_is_defused_and_one_line(self):
        note = _note(title="@everyone look\n**bold** `code` <@&5>", repo_is_public=True)
        assert "@everyone" not in note
        assert note.count("\n") == 1  # only the line before the link
        assert "`" not in note
        assert "\\*\\*bold\\*\\*" in note

    def test_long_title_truncated(self):
        note = _note(title="x" * 500, repo_is_public=True)
        assert "x" * 149 + "…" in note
        assert "x" * 150 not in note

    def test_empty_title(self):
        assert "Untitled report" in _note(title="  ", repo_is_public=True)

    def test_masked_link_in_title_is_escaped(self):
        note = _note(title="[details](https://example.org)", repo_is_public=True)
        assert "\\[details\\](https://example.org)" in note
        assert "[details]" not in note.replace("\\[details\\]", "")


class TestRepoIsPublic:
    async def test_none_or_unconfigured_is_private(self):
        assert await repo_is_public(None) is False
        client = MagicMock(is_configured=False)
        assert await repo_is_public(client) is False

    async def test_reads_client(self):
        client = MagicMock(is_configured=True)
        client.is_public_repo = AsyncMock(return_value=True)
        assert await repo_is_public(client) is True

    async def test_error_means_private(self):
        client = MagicMock(is_configured=True)
        client.is_public_repo = AsyncMock(side_effect=RuntimeError("boom"))
        assert await repo_is_public(client) is False


def _reporter():
    user = MagicMock()
    user.id = 7
    user.mention = "<@1>"
    return user


async def _post(channel, **kw):
    args = dict(repo_name="Widgets", category="error", title="Crash",
                report_id=3, github_url=URL, is_public=False)
    args.update(kw)
    await BBSBot._post_public_report_note(MagicMock(), channel, _reporter(), **args)


class TestPostPublicReportNote:
    async def test_posts_without_pings_and_link_for_private(self):
        channel = MagicMock()
        channel.send = AsyncMock()
        await _post(channel)
        channel.send.assert_awaited_once()
        text = channel.send.await_args.args[0]
        kwargs = channel.send.await_args.kwargs
        assert URL not in text
        assert kwargs["allowed_mentions"].users is False
        assert kwargs["allowed_mentions"].everyone is False

    async def test_public_repo_link_posted(self):
        channel = MagicMock()
        channel.send = AsyncMock()
        await _post(channel, is_public=True)
        assert URL in channel.send.await_args.args[0]
        assert channel.send.await_args.kwargs["suppress_embeds"] is False

    async def test_skips_dm_and_missing_channel(self):
        dm = MagicMock(spec=discord.DMChannel)
        dm.send = AsyncMock()
        await _post(dm)
        dm.send.assert_not_awaited()
        await _post(None)  # no error

    async def test_send_failure_does_not_raise(self):
        channel = MagicMock()
        channel.send = AsyncMock(side_effect=RuntimeError("no perms"))
        await _post(channel)


class TestInterviewDraftNoteChannel:
    """The note goes where the user submitted, not where the draft began."""

    def _bot(self):
        bot = MagicMock()
        bot.get_guild.return_value = None
        bot.storage.get_report_repo = AsyncMock(
            return_value=(1, "Widgets", "acme/widgets", ["error"], True)
        )
        bot.storage.create_report = AsyncMock(return_value=9)
        bot.storage.update_report_target_repo = AsyncMock()
        bot.storage.update_report_github_url = AsyncMock()
        bot.storage.update_draft_status = AsyncMock()
        bot._post_public_report_note = AsyncMock()
        bot.storage.transition_draft_status = AsyncMock(return_value=True)
        bot.storage.get_report_draft = AsyncMock(return_value={"id": 5, "status": "submitting"})
        # The target is read before the token check: this row's legacy target.
        from app.report_visibility import ReportTarget
        bot._report_target = AsyncMock(
            return_value=ReportTarget(repo="acme/widgets", public=False, private_repo=None)
        )
        return bot

    def _draft(self):
        return {"id": 5, "guild_id": 42, "user_id": "7", "channel_id": 111, "thread_id": None,
                "project": "Widgets", "category": "error", "title": "Secret title",
                "description": "d", "attachments": []}

    async def test_note_uses_submit_channel(self, monkeypatch):
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        bot = self._bot()
        submit_channel = MagicMock()
        await BBSBot._submit_interview_draft(bot, self._draft(), _reporter(), channel=submit_channel)
        bot._post_public_report_note.assert_awaited_once()
        assert bot._post_public_report_note.await_args.args[0] is submit_channel
        bot.get_channel.assert_not_called()

    async def test_no_channel_no_note(self, monkeypatch):
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        bot = self._bot()
        await BBSBot._submit_interview_draft(bot, self._draft(), _reporter())
        bot._post_public_report_note.assert_not_awaited()
