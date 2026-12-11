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
