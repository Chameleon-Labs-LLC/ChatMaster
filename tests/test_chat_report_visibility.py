"""AI chat report Confirm: the decision model screens it (issue #44).

The Confirm press is the reporter's own interaction, so a report to a target
marked public is screened (patterns, then the decision model) and, when
eligible, the reporter is asked before anything is posted publicly. The quick
path (no Confirm, no interaction) still files privately (``no_consent``).
"""
from __future__ import annotations

from types import SimpleNamespace

from app.report_visibility import REPORT_QUESTIONS, report_model_state, screening_text
from tests import test_report_project_visibility as _project
from tests.test_report_project_visibility import (
    DETAILS,
    GUILD,
    PRIVATE_REPO,
    PROJECT,
    PUBLIC_REPO,
    TITLE,
    FakeModel,
    add_public_target,
    consent_messages,
    make_interaction,
    report_row,
)

env = _project.env  # the /report project test harness, reused as a fixture


async def _file(env, interaction, *, details=DETAILS, has_attachment=False, expected_destination=None):
    store = env.store
    report_id = await store.create_report(
        guild_id=GUILD, user_id=interaction.user.id if interaction else 1001,
        category="error", title=TITLE, details=details,
    )
    repo_config = await store.get_report_repo(GUILD, PROJECT)
    user = interaction.user if interaction else SimpleNamespace(
        id=1001, display_name="Alice Full", name="alice_the_reporter",
    )
    return report_id, await env.bot._file_chat_report_issue(
        guild=SimpleNamespace(id=GUILD, name="Secret Guild Name"),
        user=user,
        report_id=report_id,
        repo_config=repo_config,
        title=TITLE,
        details=details,
        category="error",
        extra_labels=None,
        has_attachment=has_attachment,
        private_issue_kwargs=dict(
            title=TITLE, body=f"full body\n\n{details}", category="error",
            reporter="alice_the_reporter", reporter_display_name="Alice Full",
            reporter_user_id=user.id, server="Secret Guild Name",
        ),
        interaction=interaction,
        expected_destination=expected_destination,
    )


async def test_confirmed_chat_report_is_screened_and_offered_publicly(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction(consent="public")

    report_id, (filing, target_public, _note, show_link) = await _file(env, interaction)

    assert model.calls == [report_model_state(screening_text(TITLE, DETAILS))]
    assert len(consent_messages(interaction)) == 1
    (url, payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PUBLIC_REPO}/issues"
    assert "Alice Full" not in payload["body"] and "alice_the_reporter" not in payload["body"]
    assert filing.filed_in == "public" and target_public and show_link
    assert (await report_row(env.store, report_id))[1:] == ("public", "consented")


async def test_confirmed_chat_report_flagged_by_model_files_privately(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel({name: 0.9 for name in REPORT_QUESTIONS})
    interaction = make_interaction()  # no consent message may open

    report_id, (filing, _public, _note, _show) = await _file(env, interaction)

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
    assert filing.filed_in == "private"
    assert (await report_row(env.store, report_id))[1:] == ("private", "model_flagged")


async def test_confirmed_chat_report_with_attachment_skips_model(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model
    interaction = make_interaction()

    report_id, _ = await _file(env, interaction, has_attachment=True)

    assert model.calls == []
    assert (await report_row(env.store, report_id))[1:] == ("private", "has_attachment")


async def test_chat_report_reporter_declines_files_nothing(env):
    await add_public_target(env.store)
    env.bot.decision_model = FakeModel()
    interaction = make_interaction(consent="cancel")

    report_id, (filing, _public, note, show_link) = await _file(env, interaction)

    assert filing is None and env.session.posts == []
    assert note and f"#{report_id}" in note and not show_link


async def test_quick_chat_report_without_interaction_stays_private(env):
    await add_public_target(env.store)
    model = FakeModel()
    env.bot.decision_model = model

    report_id, _ = await _file(env, None)

    assert model.calls == []
    assert (await report_row(env.store, report_id))[1:] == ("private", "no_consent")


async def test_destination_changed_after_confirm_files_nothing(env):
    """#18: the reporter agreed to one destination at Confirm; a target that
    resolves elsewhere at filing time files nothing (target_changed)."""
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    interaction = make_interaction()

    report_id, (filing, _public, _note, _show) = await _file(
        env, interaction, expected_destination="org/somewhereelse",
    )

    assert env.session.posts == []
    assert (await report_row(env.store, report_id))[1:] == ("private", "target_changed")


async def test_unchanged_destination_after_confirm_files(env):
    await env.store.add_report_repo(
        guild_id=GUILD, name=PROJECT, repo=PRIVATE_REPO, categories=["error"],
    )
    interaction = make_interaction()

    await _file(env, interaction, expected_destination=PRIVATE_REPO.lower())

    (url, _payload), = env.session.posts
    assert url == f"https://api.github.com/repos/{PRIVATE_REPO}/issues"
