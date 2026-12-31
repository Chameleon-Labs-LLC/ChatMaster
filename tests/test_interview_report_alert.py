"""Interview reports DM the reporter and subscribed admins, like /report does.

This is how staff learn of an interview report the daily GitHub issue cap
kept off GitHub (issue #88 follow-up).
"""
from unittest.mock import AsyncMock, MagicMock

from app.discord_client import BBSBot
from app.report_visibility import ReportTarget


def _reporter():
    user = MagicMock()
    user.id = 7
    user.name = "reporter"
    user.display_name = "Reporter"
    return user


def _bot(guild):
    bot = MagicMock()
    bot.get_guild.return_value = guild
    bot.storage.get_report_repo = AsyncMock(
        return_value=(1, "Widgets", "acme/widgets", ["error"], True)
    )
    bot.storage.create_report = AsyncMock(return_value=9)
    bot.storage.update_report_target_repo = AsyncMock()
    bot.storage.update_report_github_url = AsyncMock()
    bot.storage.update_draft_status = AsyncMock()
    bot._post_public_report_note = AsyncMock()
    bot._notify_admins_mods_report = AsyncMock()
    bot.storage.transition_draft_status = AsyncMock(return_value=True)
    bot.storage.release_submitting_draft = AsyncMock(return_value=True)
    bot.storage.get_report_draft = AsyncMock(return_value={"id": 5, "status": "submitting"})
    # The target is read before the token check: this row's legacy target.
    bot._report_target = AsyncMock(
        return_value=ReportTarget(repo="acme/widgets", public=False, private_repo=None)
    )
    return bot


def _draft():
    return {"id": 5, "guild_id": 42, "user_id": "7", "channel_id": 111, "thread_id": None,
            "project": "Widgets", "category": "error", "title": "Crash on save",
            "description": "It crashes", "attachments": []}


async def test_interview_submit_notifies_admins(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    guild = MagicMock()
    guild.name = "Acme"
    bot = _bot(guild)
    user = _reporter()
    await BBSBot._submit_interview_draft(bot, _draft(), user)
    bot._notify_admins_mods_report.assert_awaited_once()
    kw = bot._notify_admins_mods_report.await_args.kwargs
    assert kw["guild"] is guild and kw["reporter"] is user
    assert kw["report_id"] == 9 and kw["title"] == "Crash on save"
    assert kw["github_url"] is None
    # No GitHub issue, so the full formatted interview is attached
    assert kw["full_text"] and "It crashes" in kw["full_text"]


async def test_interview_submit_without_guild_skips_alert(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    bot = _bot(None)
    await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    bot._notify_admins_mods_report.assert_not_awaited()


async def test_alert_failure_does_not_break_submit(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    guild = MagicMock()
    guild.name = "Acme"
    bot = _bot(guild)
    bot._notify_admins_mods_report = AsyncMock(side_effect=RuntimeError("dm closed"))
    result = await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    assert "#9" in result


async def test_null_title_and_category_still_alert(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    guild = MagicMock()
    guild.name = "Acme"
    bot = _bot(guild)
    draft = _draft() | {"title": None, "category": None}
    await BBSBot._submit_interview_draft(bot, draft, _reporter())
    kw = bot._notify_admins_mods_report.await_args.kwargs
    assert kw["title"] == "Untitled Report" and kw["category"] == "suggestion"


async def test_only_owner_can_submit(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    guild = MagicMock()
    bot = _bot(guild)
    other = _reporter()
    other.id = 8
    result = await BBSBot._submit_interview_draft(bot, _draft(), other)
    assert "Only the person" in result
    bot.storage.create_report.assert_not_awaited()
    bot._notify_admins_mods_report.assert_not_awaited()


async def test_second_submit_is_refused(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    bot = _bot(MagicMock())
    # Another press already moved the draft out of "active"
    bot.storage.transition_draft_status = AsyncMock(return_value=False)
    result = await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    assert "already submitted" in result
    bot.storage.create_report.assert_not_awaited()


async def test_submit_claims_then_marks_submitted(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    bot = _bot(MagicMock())
    await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    calls = [c.args for c in bot.storage.transition_draft_status.await_args_list]
    assert calls == [(5, "active", "submitting"), (5, "submitting", "submitted")]


async def test_failed_submit_hands_draft_back(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    import pytest
    bot = _bot(MagicMock())
    bot.storage.create_report = AsyncMock(side_effect=RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    bot.storage.release_submitting_draft.assert_awaited_once_with(5)


async def test_release_is_retried(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    import pytest
    import app.discord_client as dc
    monkeypatch.setattr(dc.asyncio, "sleep", AsyncMock())
    bot = _bot(MagicMock())
    bot.storage.create_report = AsyncMock(side_effect=RuntimeError("db down"))
    bot.storage.release_submitting_draft = AsyncMock(side_effect=[RuntimeError("db down"), True])
    with pytest.raises(RuntimeError):
        await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    assert bot.storage.release_submitting_draft.await_count == 2
    bot.storage.create_report.assert_awaited_once()


async def test_final_status_failure_still_notifies(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    bot = _bot(MagicMock())
    import app.discord_client as dc
    monkeypatch.setattr(dc.asyncio, "sleep", AsyncMock())
    bot.storage.transition_draft_status = AsyncMock(
        side_effect=[True, RuntimeError("locked"), RuntimeError("locked"), RuntimeError("locked")]
    )
    result = await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    assert "#9" in result
    bot._notify_admins_mods_report.assert_awaited_once()


async def test_final_status_write_is_retried(monkeypatch):
    for var in ("GITHUB_TOKEN", "GITHUB_TOKEN_CL", "GITHUB_TOKEN_PE"):
        monkeypatch.delenv(var, raising=False)
    import app.discord_client as dc
    monkeypatch.setattr(dc.asyncio, "sleep", AsyncMock())
    bot = _bot(MagicMock())
    bot.storage.transition_draft_status = AsyncMock(side_effect=[True, RuntimeError("locked"), True])
    await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    calls = [c.args for c in bot.storage.transition_draft_status.await_args_list]
    assert calls[1:] == [(5, "submitting", "submitted")] * 2
    bot.storage.create_report.assert_awaited_once()


async def test_a_draft_deleted_after_the_claim_is_not_saved_or_filed(monkeypatch):
    """The owner's /privacy delete ran after Submit claimed the draft: it
    removed the draft, so nothing of it is saved, filed or announced
    (ops #182)."""
    from app.discord_client import _PRIVACY_DRAFT_GONE_NOTE

    bot = _bot(MagicMock())
    bot.storage.get_report_draft = AsyncMock(return_value=None)
    result = await BBSBot._submit_interview_draft(bot, _draft(), _reporter())
    assert result == _PRIVACY_DRAFT_GONE_NOTE
    bot.storage.create_report.assert_not_awaited()
    bot._notify_admins_mods_report.assert_not_awaited()
    bot._post_public_report_note.assert_not_awaited()


async def test_interview_fallback_passes_reporter_and_server_id_even_uncached(monkeypatch):
    # The fallback has no interaction: it names the reporter and the server
    # by id, so the screening checks run even when the server is not cached.
    from app.discord_client import FilingResult

    bot = _bot(None)  # get_guild finds nothing
    bot._report_target = AsyncMock(
        return_value=ReportTarget(repo="acme/widgets", public=True, private_repo="acme/private")
    )
    bot._interview_draft_flags = MagicMock(return_value=(False, False))
    bot._decide_report = AsyncMock(return_value=("private", "no_consent", {}))
    bot._file_decided_report = AsyncMock(return_value=(
        FilingResult(url=None, cap_notice=None, filed_in="none", client=None), None, False,
    ))
    user = _reporter()
    await BBSBot._submit_interview_draft(bot, _draft(), user)
    kw = bot._decide_report.await_args.kwargs
    assert kw["reporter"] is user and kw["guild_id"] == 42
