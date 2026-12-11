"""Chat-based report filing: report context, intent detection, request cleanup."""
from app.discord_client import prepare_report_requests, report_context_turns, report_user_text
from app.message_intent import detect_new_report_request, report_request_names_project, starts_new_report
from app.tools import ReportCreationRequest, get_pipeline_registry


def _turn(role, text):
    return {"role": role, "content": text}


class TestReportContextTurns:
    def test_new_report_gets_no_earlier_context(self):
        old = _turn("user", "unrelated chat")
        start = _turn("user", "file a bug for CM")
        history = [old, start]
        assert report_context_turns(history, start, start) == []

    def test_follow_up_keeps_report_turns_only(self):
        old = _turn("user", "unrelated chat")
        start = _turn("user", "file a bug for CM")
        ask = _turn("assistant", "What happened?")
        current = _turn("user", "It crashes on /help")
        history = [old, start, ask, current]
        assert report_context_turns(history, start, current) == [start, ask]

    def test_matches_by_identity_not_equality(self):
        # Same text earlier in history must not be taken as the start.
        earlier_twin = _turn("user", "file a bug for CM")
        between = _turn("assistant", "Filed.")
        start = _turn("user", "file a bug for CM")
        current = _turn("user", "details here")
        history = [earlier_twin, between, start, current]
        assert report_context_turns(history, start, current) == [start]

    def test_trimmed_start_falls_back_to_recent_turns(self):
        start = _turn("user", "file a bug for CM")  # no longer in history
        history = [_turn("user", f"m{i}") for i in range(20)]
        current = history[-1]
        turns = report_context_turns(history, start, current, max_turns=5)
        assert turns == history[-6:-1]


class TestReportIntent:
    def test_plain_requests(self):
        for text in ["file a bug for CM", "error for CM crash", "report a bug", "create a report"]:
            assert detect_new_report_request(text), text

    def test_conversational_lead_in(self):
        for text in [
            "can you file a bug for ChatMaster",
            "please create a report",
            "hey, report a bug in IAI",
            "I'd like to submit an issue",
            "could you open a new issue for QS",
        ]:
            assert detect_new_report_request(text), text

    def test_ordinary_chat_is_not_a_report(self):
        for text in [
            "what is a bug bounty?",
            "how do I report someone to Discord?",
            "my book report is due tomorrow",
            "can you help me with my code",
        ]:
            assert not detect_new_report_request(text), text


class TestPrepareReportRequests:
    def test_dedupes_same_project_and_title(self):
        a = ReportCreationRequest("ChatMaster", "error", "Crash", "Details A")
        b = ReportCreationRequest("chatmaster", "error", "crash ", "Details B")
        assert prepare_report_requests([a, b], "msg") == [a]

    def test_details_equal_to_title_use_user_text(self):
        req = ReportCreationRequest("QuickStock", "suggestion", "printing label", "printing label")
        text = "report - QS - suggestion - printing label - when I scan the QR code my phone has no app for it"
        prepare_report_requests([req], text)
        assert req.details == text

    def test_real_details_are_kept(self):
        req = ReportCreationRequest("ChatMaster", "error", "Crash", "It crashes when I run /help twice.")
        prepare_report_requests([req], "yes do it")
        assert req.details == "It crashes when I run /help twice."


class TestCreateReportToolDescription:
    def _desc(self):
        schemas = get_pipeline_registry().get_openai_schemas()
        return next(s for s in schemas if s["function"]["name"] == "create_report")["function"]

    def test_allows_follow_up_turns(self):
        desc = self._desc()["description"]
        # The old wording limited the tool to the CURRENT message, which
        # blocked filing once the user answered a follow-up question.
        assert "CURRENT message" not in desc
        assert "earlier in the same report conversation" in desc


class TestReportUserText:
    def test_outside_report_mode_uses_current_message(self):
        assert report_user_text([], None, "just this", in_report=False) == "just this"

    def test_joins_user_turns_of_active_report_only(self):
        old = _turn("user", "[Leland]: unrelated chat")
        start = _turn("user", "[Leland]: file a bug: it crashes when I run /help twice")
        ask = _turn("assistant", "Which project?")
        answer = _turn("user", "[Leland]: ChatMaster")
        history = [old, start, ask, answer]
        text = report_user_text(history, start, "ChatMaster", in_report=True)
        assert "unrelated chat" not in text
        assert "it crashes when I run /help twice" in text
        assert text.endswith("ChatMaster")
        assert "[Leland]" not in text

    def test_last_answer_does_not_replace_description(self):
        start = _turn("user", "file a bug: the bot crashes on startup")
        answer = _turn("user", "ChatMaster")
        req = ReportCreationRequest("ChatMaster", "error", "Crash on startup", "")
        text = report_user_text([start, answer], start, "ChatMaster", in_report=True)
        prepare_report_requests([req], text)
        assert "crashes on startup" in req.details


class TestReportAuthorFilter:
    def test_other_participants_turns_are_left_out(self):
        start = _turn("user", "[Leland]: file a bug: the bot crashes on startup")
        other = _turn("user", "[Nick]: my password is hunter2")
        answer = _turn("user", "[Leland]: ChatMaster")
        text = report_user_text([start, other, answer], start, "ChatMaster", True, author_name="Leland")
        assert "hunter2" not in text
        assert "crashes on startup" in text


class TestReportRequestNamesProject:
    def test_names_project(self):
        assert report_request_names_project("file a bug for IAI")
        assert report_request_names_project("error in CM")

    def test_submit_without_project(self):
        assert not report_request_names_project("please create a report")
        assert not report_request_names_project("ok file it")


class TestFollowUpPhrasesKeepReport:
    def test_generic_references_are_not_projects(self):
        for text in ["please create a report for me", "file it in the thread", "submit a bug with the details above"]:
            assert not report_request_names_project(text), text

    def test_aliases_dedupe_together(self):
        a = ReportCreationRequest("CM", "error", "Crash", "A")
        b = ReportCreationRequest("ChatMaster", "error", "Crash", "B")
        assert prepare_report_requests([a, b], "msg") == [a]


class TestQueuedReportResultText:
    async def test_result_does_not_promise_confirmation(self):
        from app.tool_pipeline import ToolContext
        reg = get_pipeline_registry()
        result = await reg.execute(
            "create_report",
            {"project": "ChatMaster", "category": "error", "title": "Crash", "details": "It crashes."},
            ToolContext(),
        )
        # Quick reports are filed directly, so the model must not ask the
        # user to confirm a report that is already filed.
        assert "confirm" not in result.content.lower()
        assert "do not call create_report again" in result.content.lower()


class TestStartsNewReport:
    def test_same_project_submits_active_report(self):
        assert not starts_new_report("please create a report for CM", "[Leland]: file a bug for ChatMaster")

    def test_explicit_new_report(self):
        assert starts_new_report("please create a new report", "file a bug for CM")
        assert starts_new_report("another bug for CM", "file a bug for CM")

    def test_other_project_is_new(self):
        assert starts_new_report("file a bug for IAI", "file a bug for CM")

    def test_no_project_submits(self):
        assert not starts_new_report("ok file it", "file a bug for CM")

    def test_new_in_details_does_not_reset(self):
        assert not starts_new_report("please create a report for CM: login fails for new users", "file a bug for CM")


def test_end_report_keeps_other_members_staged_images():
    from app.discord_client import _Session

    s = _Session(channel_id=1)
    s.in_report = True
    s.report_attachments = [(1.0, 10, "alice.png"), (2.0, 20, "bob.png")]
    s.end_report(10)
    assert s.in_report is False
    assert [who for _, who, _ in s.report_attachments] == [20]
    s.end_report()
    assert s.report_attachments == []
