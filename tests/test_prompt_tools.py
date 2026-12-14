"""Issue #116: the system prompt must only advertise tools that are bound."""
from types import SimpleNamespace

from app.prompt_tools import (
    bound_tool_names,
    indexed_repos_context,
    legacy_tool_guidance,
    report_context,
    repo_priority_context,
)

TOOL_NAMES = ("search_codebase", "list_symbols", "create_report")


def _registry(*names):
    return SimpleNamespace(tools={n: object() for n in names})


def test_tools_disabled_binds_nothing():
    reg = _registry("search_codebase", "list_symbols", "create_report")
    assert bound_tool_names(False, reg, has_llm=True) == frozenset()


def test_pipeline_binds_registry_tools():
    reg = _registry("search_codebase", "list_symbols", "create_report")
    assert bound_tool_names(True, reg, has_llm=True) == {"search_codebase", "list_symbols", "create_report"}


def test_no_registry_falls_back_to_legacy_repo_tools():
    names = bound_tool_names(True, None, has_llm=True)
    assert "search_codebase" in names
    assert "create_report" not in names


def test_repos_context_without_code_search_names_no_tool():
    text = indexed_repos_context(["• ImageAI (https://github.com/x/ImageAI)"], code_search=False)
    assert "ImageAI" in text
    for name in TOOL_NAMES:
        assert name not in text


def test_repos_context_with_code_search_names_tools():
    text = indexed_repos_context(["• ImageAI (u)"], code_search=True)
    assert "search_codebase" in text and "list_symbols" in text


def test_report_context_without_tool_points_to_slash_report():
    text = report_context("ChatMaster, ImageAI", create_report=False)
    assert "create_report" not in text
    assert "/report" in text
    assert "ChatMaster, ImageAI" in text


def test_report_context_with_tool_mentions_it():
    assert "create_report" in report_context("ChatMaster", create_report=True)


def test_legacy_guidance_names_only_bound_tools():
    bound = {"fetch_github_repo", "search_codebase", "get_file_content", "list_symbols"}
    text = legacy_tool_guidance(bound, channel_query=True, file_request=True)
    for name in bound:
        assert name in text
    assert "search_channel_messages" not in text
    assert "create_file" not in text


def test_legacy_guidance_includes_channel_and_file_when_bound():
    text = legacy_tool_guidance({"search_channel_messages", "create_file"}, True, True)
    assert "DETECTED CHANNEL/MESSAGE REQUEST" in text
    assert "DETECTED FILE CREATION REQUEST" in text


def test_priority_context_names_repo():
    text = repo_priority_context("ImageAI", "https://github.com/x/ImageAI")
    assert "search_codebase" in text and "ImageAI" in text


# --- ops #153: a failed repository read is told to the user ---------------

def test_honesty_rule_is_in_every_block_that_offers_repo_tools():
    from app.prompt_tools import REPO_HONESTY_RULE

    assert REPO_HONESTY_RULE in indexed_repos_context(["• R (u)"], code_search=True)
    assert REPO_HONESTY_RULE in repo_priority_context("R", "u")
    assert REPO_HONESTY_RULE in legacy_tool_guidance({"search_codebase"})
    # No repository tools bound: no rule about them.
    assert REPO_HONESTY_RULE not in legacy_tool_guidance({"web_search"})
    # Tools off already has its own "you cannot look inside" wording.
    assert REPO_HONESTY_RULE not in indexed_repos_context(["• R (u)"], code_search=False)


def test_unavailable_list_note_names_no_tools_or_repositories():
    from app.prompt_tools import REPO_LIST_UNAVAILABLE_CONTEXT

    assert "could not be loaded" in REPO_LIST_UNAVAILABLE_CONTEXT
    for word in ("search_codebase", "list_symbols", "github.com"):
        assert word not in REPO_LIST_UNAVAILABLE_CONTEXT


def test_repo_read_failed_truth_table():
    from types import SimpleNamespace as Call
    from app.prompt_tools import repo_read_failed

    def calls(*pairs):
        return [Call(name=n, result_status=s) for n, s in pairs]

    assert repo_read_failed([]) is False
    assert repo_read_failed(calls(("web_search", "error"))) is False
    assert repo_read_failed(calls(("search_codebase", "error"))) is True
    assert repo_read_failed(calls(("search_codebase", "error"), ("list_symbols", "error"))) is True
    # One good read is enough: the reply can rest on it.
    assert repo_read_failed(calls(("search_codebase", "error"), ("get_file_content", "success"))) is False
    # A search that ran and found nothing reports success.
    assert repo_read_failed(calls(("search_codebase", "success"))) is False
    assert repo_read_failed(calls(("search_codebase", "error"), ("web_search", "success"))) is True


async def test_a_failed_repository_list_lookup_tells_the_model():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.discord_client import BBSBot
    from app.prompt_tools import REPO_LIST_UNAVAILABLE_CONTEXT

    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(
        list_indexed_repositories=AsyncMock(side_effect=RuntimeError("db locked"))
    )
    context, repos = await BBSBot._get_indexed_repos_context(bot, "42", user_id="7")
    assert context == REPO_LIST_UNAVAILABLE_CONTEXT
    assert repos == []


def test_honesty_rule_keeps_an_empty_search_apart_from_a_failed_read():
    from app.prompt_tools import REPO_HONESTY_RULE

    failed, _, rest = REPO_HONESTY_RULE.partition("If a search ran")
    assert "could not read" in failed and "no results" not in failed
    assert "found no matches" in rest and "not a failed read" in rest
