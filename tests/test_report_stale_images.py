"""Images staged earlier in a chat go on a new report only when the report
request points back at one (private tracker issue 162; issue #39 kept)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.discord_client as dc
from app.attachment_memory import (
    report_excludes_attachment, report_offers_attachment, report_references_attachment,
)

ME, OTHER = 200, 201


def _att(i, name="shot.png"):
    return SimpleNamespace(id=i, filename=name, content_type="image/png", size=10,
                           url=f"https://cdn.example/{i}/{name}")


@pytest.mark.parametrize("request_text", [
    "I want to report a bug in ChatMaster: the /ping reply is slow.",
    "file a bug: help text has a typo",
    "report an error, the bot crashed",
    "Please submit a suggestion for dark mode",
    # Council review: a bug about images, or an explicit exclusion, is not a
    # reference to earlier images.
    "report a bug in ChatMaster: images do not load",
    "the image doesn't load in the preview",
    "report a bug in ChatMaster: do not include screenshots",
    "report it without the screenshot",
    "",
])
def test_unrelated_request_does_not_point_back(request_text):
    assert report_references_attachment(request_text) is False


@pytest.mark.parametrize("request_text", [
    "can you file this as a bug?",          # issue #39
    "please report it",
    "file that for me",
    "file a bug about it",
    "report a bug, see the screenshot above",
    "my picture shows the crash, file a bug",
    "bug: the image I sent shows the error",
    "attach these to a bug report",
])
def test_request_that_points_back(request_text):
    assert report_references_attachment(request_text) is True


NOW = 10_000.0
UNRELATED = "I want to report a bug in ChatMaster: the /ping reply is slow."


def _session(**kw):
    s = dc._Session(channel_id=100)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _ids(atts):
    return [a.id for a in atts]


def test_quick_report_leaves_an_unrelated_earlier_screenshot_off():
    # Outside report mode ("quick error for CM ..."): the report begins now.
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    assert s.report_images(ME, UNRELATED, now=NOW) == []


def test_report_mode_leaves_an_unrelated_earlier_screenshot_off():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 20)  # during it
    assert _ids(s.report_images(ME, UNRELATED, now=NOW)) == [2]


def test_text_pointing_back_brings_earlier_images():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    text = UNRELATED + "\n\nsee the screenshot above"
    assert _ids(s.report_images(ME, text, now=NOW)) == [1]


def test_offered_image_survives_a_later_report_start():
    # Council review: "can you file this?" with a screenshot is not a report
    # start; the clarification that follows is. The screenshot stays.
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60,
                             offered=report_offers_attachment("can you file this as a bug?"))
    s.in_report, s.report_started_at = True, NOW - 30
    assert _ids(s.report_images(ME, "bug for CM: the Save button crashes", now=NOW)) == [1]


def test_window_and_author_still_apply():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME,
                             now=NOW - dc.REPORT_ATTACHMENT_WINDOW_SECONDS - 1, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, now=NOW - 10, offered=True)
    assert s.report_images(ME, "file this", now=NOW) == []
    assert _ids(s.report_images(OTHER, "file this", now=NOW)) == [2]


def test_dropping_images_forgets_their_offer():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, offered=True)
    s.end_report(ME)
    assert s.report_offered == {2}
    s.drop_report_attachments()
    assert s.report_offered == set() and s.report_attachments == []


def test_end_report_still_drops_only_that_author():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME)
    s.add_report_attachments([_att(2)], author_id=OTHER)
    s.in_report = True
    s.end_report(ME)
    assert s.in_report is False
    assert _ids(s.staged_report_attachments(OTHER)) == [2]
    assert s.staged_report_attachments(ME) == []


# ------------------------------------------------ council review, round 2


@pytest.mark.parametrize("text, offered", [
    ("can you file this as a bug?", True),
    ("report these please", True),
    ("attach this to the report", True),
    ("What does this screenshot say?", False),   # a reference, not an offer
    ("Can you explain this image?", False),
    ("add this to my shopping list", False),
    ("file this, but don't include the screenshot", False),
])
def test_offer_needs_a_filing_request(text, offered):
    assert report_offers_attachment(text) is offered


def test_image_discussed_in_chat_stays_off_a_later_report():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60,
                             offered=report_offers_attachment("What does this screenshot say?"))
    assert s.report_images(ME, UNRELATED, now=NOW) == []


@pytest.mark.parametrize("text", [
    "actually don't include the screenshot, file it",
    "report a bug for CM without images: /ping is slow",
])
def test_exclusion_wins_over_every_rule(text):
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60, offered=True)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 10)   # during it
    assert report_excludes_attachment(text)
    # The handler sets the reporter's flag on such a turn.
    s.report_excluded.add(ME)
    assert s.report_images(ME, text, now=NOW) == []
    # The caller's decision (flag plus current message) also wins.
    s.report_excluded.clear()
    assert s.report_images(ME, text, now=NOW, excluded=True) == []


def test_exclusion_also_leaves_out_the_requests_own_images():
    s = _session()
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    args = dc._report_image_args(s, message, "file a bug without images: it crashes")
    assert args == {"session_attachments": [], "message_attachments": False}
    args = dc._report_image_args(s, message, "file a bug: it crashes")
    assert args["message_attachments"] is True


def test_clearing_offers_is_per_author():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, offered=True)
    s.clear_report_offers(ME)
    assert s.report_offered == {2}
    # The image stays staged; it just no longer rides along on its own.
    assert _ids(s.staged_report_attachments(ME)) == [1]


# ------------------------------------------------ CodeRabbit review


@pytest.mark.parametrize("text, refers, excludes", [
    ("report a bug: the screenshot button does not work", False, False),
    ("report a bug: no images load", False, False),
    ("don\u2019t include the screenshot", False, True),     # curly apostrophe
    ("no attachments please", False, True),
    ("see the screenshot above", True, False),
])
def test_reference_and_exclusion_constructions(text, refers, excludes):
    assert report_references_attachment(text) is refers
    assert report_excludes_attachment(text) is excludes


def test_offer_may_name_the_image():
    assert report_offers_attachment("attach this screenshot to the report") is True
    assert report_offers_attachment("add this to my shopping list") is False


def test_exclusion_is_kept_for_the_rest_of_the_report():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 10)
    s.report_excluded.add(ME)        # said earlier in this report
    assert s.report_images(ME, "ok, file it", now=NOW) == []
    s.end_report(ME)
    assert ME not in s.report_excluded


def test_full_message_decides_when_history_holds_a_shortened_copy():
    s = _session(in_report=True, report_started_at=NOW - 30)
    full = "bug for CM: " + "x" * 3000 + " please file it without images"
    turn = {"role": "user", "content": full[:2000]}     # history's copy
    s.history, s.report_start_turn = [turn], turn
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    args = dc._report_image_args(s, message, full)
    assert args == {"session_attachments": [], "message_attachments": False}


def test_failed_report_keeps_its_images_for_the_retry():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)   # before: unrelated
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 10)   # for the report
    s.add_report_attachments([_att(3)], author_id=OTHER, now=NOW - 10)
    s.keep_report_images_for_retry(ME)
    s.in_report = False
    # The retry starts a new report later; the failed report's image stays.
    s.in_report, s.report_started_at = True, NOW + 5
    assert _ids(s.report_images(ME, UNRELATED, now=NOW + 10)) == [2]


def test_leave_report_mode_after_failure_keeps_images():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 10)
    dc.BBSBot._leave_report_mode_after_llm_failure(s, ME)
    assert s.in_report is False and s.report_offered == {2}


# ------------------------------------------------ follow-up #65


def test_about_this_followed_by_a_noun_is_not_a_reference():
    assert report_references_attachment("report a bug about this feature") is False
    assert report_references_attachment("file a bug about it") is True


def test_quick_report_does_not_take_the_window_on_a_reference():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)              # unrelated
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 50, offered=True)
    text = "quick bug for CM: my photos don't upload"
    assert _ids(s.report_images(ME, text, now=NOW)) == [1, 2]                  # previewed path
    assert _ids(s.report_images(ME, text, now=NOW, allow_references=False)) == [2]


def test_quick_flag_reaches_report_images():
    import time

    s = _session()
    # Staged a minute ago, so a coarse clock cannot make it look new.
    s.add_report_attachments([_att(1)], author_id=ME, now=time.time() - 60)
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    text = "quick bug for CM. see the screenshot above"
    assert _ids(dc._report_image_args(s, message, text)["session_attachments"]) == [1]
    assert dc._report_image_args(s, message, text, quick=True)["session_attachments"] == []


def test_inclusion_phrase_is_recognized_without_an_exclusion():
    from app.attachment_memory import report_includes_attachment

    assert report_includes_attachment("actually, include the screenshot") is True
    assert report_includes_attachment("don't include the screenshot") is False


def test_requests_own_images_stay_unless_the_request_excludes_them():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.report_excluded.add(ME)        # earlier bug text read as an exclusion
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    args = dc._report_image_args(s, message, "ok, file it")
    assert args == {"session_attachments": [], "message_attachments": True}
    args = dc._report_image_args(s, message, "file it without images")
    assert args["message_attachments"] is False


def test_failed_report_clears_its_exclusion():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.report_excluded.add(ME)
    s.keep_report_images_for_retry(ME)
    assert ME not in s.report_excluded


# ------------------------------------------------ council review of #65


def test_later_inclusion_wins_over_an_exclusion_still_in_history():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME)
    excl = {"role": "user", "content": "me: don't include the screenshot"}
    s.history = [excl, {"role": "user", "content": "me: actually, include the screenshot after all"}]
    s.report_start_turn = excl
    # Each report turn goes through the handler's instruction step, in order.
    s.note_report_image_instruction(ME, "don't include the screenshot")
    assert ME in s.report_excluded
    s.note_report_image_instruction(ME, "actually, include the screenshot after all")
    assert ME not in s.report_excluded
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    args = dc._report_image_args(s, message, "ok, file it")
    assert _ids(args["session_attachments"]) == [1]


def test_failure_after_an_exclusion_promotes_nothing():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60, offered=True)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 10)
    s.report_excluded.add(ME)
    s.keep_report_images_for_retry(ME)
    assert s.report_offered == set() and ME not in s.report_excluded
    s.in_report = False
    assert s.report_images(ME, UNRELATED, now=NOW, allow_references=False) == []


@pytest.mark.parametrize("text", [
    "let's not include the screenshot", "I don't want to include the screenshot",
    "no need to include the screenshot",
])
def test_negated_inclusion_is_an_exclusion(text):
    from app.attachment_memory import report_includes_attachment

    assert report_excludes_attachment(text) is True
    assert report_includes_attachment(text) is False


# ------------------------------------------------ CL PR Reviewer / CodeRabbit on #67


@pytest.mark.parametrize("text", [
    "I could not upload photos to my gallery", "the bot did not send the image",
    "it does not let me add images", "it will not attach the screenshot",
    "don't forget to include the screenshot", "the app crashes when I remove images",
    "users who don't upload photos get an error",
    "suggestion: add an option to skip images in previews",
])
def test_bug_descriptions_are_not_exclusions(text):
    assert report_excludes_attachment(text) is False


@pytest.mark.parametrize("text", [
    "please don't attach the photo", "rather not attach the photo",
    "just skip the screenshot", "remove the images", "don't keep the screenshot",
])
def test_request_forms_are_exclusions(text):
    assert report_excludes_attachment(text) is True


@pytest.mark.parametrize("text, included", [
    ("actually, include the screenshot after all", True),
    ("please attach the photo", True), ("go ahead and include the images", True),
    ("keep the screenshot", True),
    ("I can't attach images in DMs", False), ("the app won't let me add photos", False),
    ("it doesn't keep images after restart", False), ("unable to use my pictures", False),
    ("don't keep the screenshot", False), ("the bot should add images to replies", False),
])
def test_inclusion_needs_a_request_without_negation(text, included):
    from app.attachment_memory import report_includes_attachment

    assert report_includes_attachment(text) is included


@pytest.mark.parametrize("text, refers", [
    ("file a bug about it please", True), ("about this please", True),
    ("report a bug about this feature", False),
])
def test_about_phrases(text, refers):
    assert report_references_attachment(text) is refers


def test_report_images_never_rescans_history_for_an_exclusion():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 10)
    assert _ids(s.report_images(ME, "don't include the screenshot. ok file it", now=NOW)) == [1]


def test_both_quick_call_sites_pass_the_quick_flag():
    import inspect

    source = inspect.getsource(dc)
    assert source.count("_report_image_args(s, message, content, quick=is_quick_report)") == 2
    assert source.count("skip_confirmation=is_quick_report") == 2


@pytest.mark.parametrize("text", [
    "the app freezes when I attach the screenshot", "it crashes if you add images",
])
def test_bug_text_with_an_inclusion_verb_does_not_undo_an_exclusion(text):
    from app.attachment_memory import report_includes_attachment

    assert report_includes_attachment(text) is False



# ------------------------------------------------ CL PR Reviewer re-review of #67


@pytest.mark.parametrize("text", [
    "don't use the screenshot", "don't post the image", "don't upload the screenshots",
    "never include the photo",
])
def test_request_verbs_restored_with_a_subject_guard(text):
    assert report_excludes_attachment(text) is True


@pytest.mark.parametrize("text, included", [
    ("1. open chat\n2. attach images\n3. it freezes", False),
    ("open settings, attach images, tap send", False),
    ("it isn't working. actually, include the screenshot", True),
])
def test_inclusion_is_judged_per_sentence_and_skips_steps(text, included):
    from app.attachment_memory import report_includes_attachment

    assert report_includes_attachment(text) is included


def test_a_numbered_step_is_not_an_exclusion():
    assert report_excludes_attachment("1. open chat\n2. remove images\n3. it freezes") is False


def test_about_this_one_is_a_reference():
    assert report_references_attachment("file a bug about this one") is True


def test_bug_text_does_not_change_the_flag():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.note_report_image_instruction(ME, "don't include the screenshot")
    s.note_report_image_instruction(ME, "the app freezes when I attach the screenshot")
    assert ME in s.report_excluded
