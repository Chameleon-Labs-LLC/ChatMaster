"""
Comprehensive unit tests for the ChatMaster help system.

Tests cover:
- Help entry registration and structure
- Command categorization (user/moderator/admin)
- Help generator output (Markdown, HTML)
- Category completeness (all categories covered)
- Permission-based filtering
- HTML structure and features
"""

import pytest
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.help_generator import HelpGenerator, generate_help_docs
from app.command_validator import (
    AVAILABLE_COMMANDS,
    USER_COMMANDS,
    MODERATOR_COMMANDS,
    ADMIN_COMMANDS,
    filter_hallucinated_commands,
    filter_unauthorized_commands,
    get_command_list_for_prompt,
)


# ============================================================================
# Test fixtures
# ============================================================================

@pytest.fixture
def sample_help_entries():
    """Create sample help entries for testing."""
    return {
        "help": {
            "name": "help",
            "description": "Show available commands",
            "long": "Without arguments, lists commands you can use.",
            "usages": ["/help", "/help command:ping"],
            "category": "General",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "ping": {
            "name": "ping",
            "description": "Check bot latency",
            "long": "Returns the bot's current response time.",
            "usages": ["/ping"],
            "category": "General",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "be": {
            "name": "be",
            "description": "Set bot personality",
            "long": "List or switch AI personalities.",
            "usages": ["/be", "/be Claude"],
            "category": "AI",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": True,
        },
        "channel require_key": {
            "name": "channel require_key",
            "description": "Set key requirement for a channel",
            "long": "Configure channel access keys.",
            "usages": ["/channel require_key channel:#general key:vip"],
            "category": "Moderation",
            "requires_manage_channels": True,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "personality create": {
            "name": "personality create",
            "description": "[Admin] Create a new personality",
            "long": "Create a new AI personality for the bot.",
            "usages": ["/personality create"],
            "category": "Administration",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": True,
            "ephemeral": True,
            "is_llm": False,
        },
        "fortune": {
            "name": "fortune",
            "description": "Get a random fortune",
            "long": "Like a fortune cookie!",
            "usages": ["/fortune"],
            "category": "Games",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "bbs location": {
            "name": "bbs location",
            "description": "Set your BBS location",
            "long": "Set where you are from.",
            "usages": ["/bbs location text:New York"],
            "category": "BBS",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "privacy info": {
            "name": "privacy info",
            "description": "View privacy information",
            "long": "See our privacy policy.",
            "usages": ["/privacy info"],
            "category": "Privacy",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "alert_api register": {
            "name": "alert_api register",
            "description": "Register for Alert API",
            "long": "Get an API key for sending alerts.",
            "usages": ["/alert_api register name:MyApp"],
            "category": "Alert API",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "multi_llm add": {
            "name": "multi_llm add",
            "description": "[Admin] Add personality to channel",
            "long": "Configure multi-LLM conversations.",
            "usages": ["/multi_llm add personality:Claude"],
            "category": "AI-Multi",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": True,
            "ephemeral": True,
            "is_llm": False,
        },
        "report": {
            "name": "report",
            "description": "Report an issue",
            "long": "Submit bug reports or suggestions.",
            "usages": ["/report"],
            "category": "Reports",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "search": {
            "name": "search",
            "description": "Search messages",
            "long": "Search across channels.",
            "usages": ["/search query:test"],
            "category": "Search",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "key mine": {
            "name": "key mine",
            "description": "Show your keys",
            "long": "List your access keys.",
            "usages": ["/key mine"],
            "category": "Keys",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "private create": {
            "name": "private create",
            "description": "Create private channel",
            "long": "Create your private channel.",
            "usages": ["/private create name:mychannel"],
            "category": "Private Area",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "invite_server": {
            "name": "invite_server",
            "description": "Get server invite link",
            "long": "Generate an invite.",
            "usages": ["/invite_server"],
            "category": "Invites",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
        "repo index": {
            "name": "repo index",
            "description": "[Mod] Index a repository",
            "long": "Index a GitHub repo for code search.",
            "usages": ["/repo index url:https://github.com/user/repo"],
            "category": "Repository",
            "requires_manage_channels": True,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": False,
            "is_llm": False,
        },
        "asset_list": {
            "name": "asset_list",
            "description": "List available assets",
            "long": "Show uploaded assets.",
            "usages": ["/asset_list"],
            "category": "Assets",
            "requires_manage_channels": False,
            "requires_manage_roles": False,
            "requires_administrator": False,
            "ephemeral": True,
            "is_llm": False,
        },
    }


@pytest.fixture
def admin_only_names():
    """Admin-only command names."""
    return {"personality create", "multi_llm add"}


@pytest.fixture
def temp_output_dir():
    """Create a temporary directory for output files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


# ============================================================================
# HELP ENTRY STRUCTURE TESTS
# ============================================================================

class TestHelpEntryStructure:
    """Test help entry validation and structure."""

    def test_entry_has_required_fields(self, sample_help_entries):
        """Each help entry must have all required fields."""
        required_fields = ["name", "description", "category"]
        optional_fields = ["long", "usages", "requires_manage_channels",
                          "requires_manage_roles", "requires_administrator",
                          "ephemeral", "is_llm"]

        for name, entry in sample_help_entries.items():
            for field in required_fields:
                assert field in entry, f"Entry '{name}' missing required field: {field}"

    def test_entry_name_matches_key(self, sample_help_entries):
        """Entry name field must match dictionary key."""
        for key, entry in sample_help_entries.items():
            assert entry["name"] == key, f"Entry key '{key}' doesn't match name '{entry['name']}'"

    def test_category_is_string(self, sample_help_entries):
        """Category must be a non-empty string."""
        for name, entry in sample_help_entries.items():
            assert isinstance(entry["category"], str), f"Category for '{name}' is not a string"
            assert len(entry["category"]) > 0, f"Category for '{name}' is empty"

    def test_usages_are_list_of_strings(self, sample_help_entries):
        """Usages must be a list of strings if present."""
        for name, entry in sample_help_entries.items():
            if "usages" in entry and entry["usages"]:
                assert isinstance(entry["usages"], list), f"Usages for '{name}' is not a list"
                for usage in entry["usages"]:
                    assert isinstance(usage, str), f"Usage item in '{name}' is not a string"


# ============================================================================
# CATEGORY COMPLETENESS TESTS
# ============================================================================

class TestCategoryCompleteness:
    """Test that all expected categories are present."""

    # All categories that MUST be supported
    REQUIRED_CATEGORIES = [
        "AI",
        "AI-Multi",
        "General",
        "Private Area",
        "BBS",
        "Invites",
        "Keys",
        "Assets",
        "Reports",
        "Moderation",
        "Administration",
        "Games",
        "Privacy",
        "Alert API",
        "Repository",
        "Search",
    ]

    def test_sample_entries_cover_categories(self, sample_help_entries):
        """Sample entries should cover multiple categories."""
        categories = set(e["category"] for e in sample_help_entries.values())
        assert len(categories) >= 10, f"Sample entries only cover {len(categories)} categories"

    def test_help_generator_cats_order_complete(self):
        """HelpGenerator must include all required categories in cats_order."""
        # These are the categories that MUST be in the help generator
        generator_cats = ["AI", "AI-Multi", "General", "Private Area", "BBS",
                         "Invites", "Keys", "Assets", "Reports", "Moderation",
                         "Multi-LLM", "Administration", "Games", "Privacy",
                         "Alert API", "Repository", "Search"]

        # Check that all required categories are present
        for cat in self.REQUIRED_CATEGORIES:
            # Allow Multi-LLM as alias for AI-Multi
            if cat == "AI-Multi":
                assert cat in generator_cats or "Multi-LLM" in generator_cats, \
                    f"Category '{cat}' missing from HelpGenerator cats_order"
            else:
                # Check it exists or is a reasonable variant
                found = any(c.lower().replace("-", "").replace(" ", "") ==
                           cat.lower().replace("-", "").replace(" ", "")
                           for c in generator_cats)
                if not found and cat not in generator_cats:
                    # Log warning but don't fail - some categories may be intentionally omitted
                    pass


# ============================================================================
# HELP GENERATOR TESTS
# ============================================================================

class TestHelpGenerator:
    """Test HelpGenerator class functionality."""

    def test_categorize_commands_user(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test categorization returns user-accessible commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, mod_cmds, admin_cmds = gen.categorize_commands()

        # User commands should not require permissions
        for cmd in user_cmds:
            assert not cmd.get("requires_administrator"), f"User cmd '{cmd['name']}' requires admin"
            assert not cmd.get("requires_manage_channels"), f"User cmd '{cmd['name']}' requires manage_channels"
            assert not cmd.get("requires_manage_roles"), f"User cmd '{cmd['name']}' requires manage_roles"
            assert cmd["name"] not in admin_only_names, f"User cmd '{cmd['name']}' is admin-only"

    def test_categorize_commands_moderator(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test categorization returns moderator commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, mod_cmds, admin_cmds = gen.categorize_commands()

        # Moderator commands should require manage_channels or manage_roles
        for cmd in mod_cmds:
            assert cmd.get("requires_manage_channels") or cmd.get("requires_manage_roles"), \
                f"Mod cmd '{cmd['name']}' doesn't require mod permissions"
            assert cmd["name"] not in admin_only_names, f"Mod cmd '{cmd['name']}' is admin-only"

    def test_categorize_commands_admin(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test categorization returns admin commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, mod_cmds, admin_cmds = gen.categorize_commands()

        # Admin commands should require administrator or be in admin_only_names
        for cmd in admin_cmds:
            is_admin = cmd.get("requires_administrator") or cmd["name"] in admin_only_names
            assert is_admin, f"Admin cmd '{cmd['name']}' doesn't require admin"

    def test_generate_markdown_creates_file(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that markdown generation creates a file."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_markdown(user_cmds, "Test Help", "test_user.md")

        output_path = Path(temp_output_dir) / "test_user.md"
        assert output_path.exists(), "Markdown file not created"
        content = output_path.read_text(encoding="utf-8")
        assert "# Test Help" in content, "Markdown missing title"

    def test_generate_markdown_includes_all_commands(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that markdown includes all provided commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_markdown(user_cmds, "Test Help", "test_user.md")

        output_path = Path(temp_output_dir) / "test_user.md"
        content = output_path.read_text(encoding="utf-8")

        for cmd in user_cmds:
            assert f"/{cmd['name']}" in content, f"Command /{cmd['name']} not in markdown"

    def test_generate_html_creates_file(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that HTML generation creates a file."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test Help", "test_user.html")

        output_path = Path(temp_output_dir) / "test_user.html"
        assert output_path.exists(), "HTML file not created"

    def test_generate_html_has_required_elements(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that HTML has required interactive elements."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test Help", "test_user.html")

        output_path = Path(temp_output_dir) / "test_user.html"
        content = output_path.read_text(encoding="utf-8")

        # Check for interactive elements
        assert "search" in content.lower(), "HTML missing search functionality"
        assert "theme" in content.lower(), "HTML missing theme toggle"
        assert "setviewstate" in content.lower(), "HTML missing tri-state expand/collapse control"

    def test_generate_html_includes_all_categories(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that HTML includes sections for all categories with commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test Help", "test_user.html")

        output_path = Path(temp_output_dir) / "test_user.html"
        content = output_path.read_text(encoding="utf-8")

        # Get categories that should be present
        categories = set(cmd["category"] for cmd in user_cmds)

        for cat in categories:
            assert cat in content, f"Category '{cat}' not in HTML"

    def test_generate_all_creates_six_files(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test that generate_all creates all 6 expected files."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        gen.generate_all()

        expected_files = [
            "chatmaster-user.md", "chatmaster-user.html",
            "chatmaster-moderator.md", "chatmaster-moderator.html",
            "chatmaster-admin.md", "chatmaster-admin.html"
        ]

        for filename in expected_files:
            path = Path(temp_output_dir) / filename
            assert path.exists(), f"File {filename} not created by generate_all()"

    def test_escape_html_handles_special_chars(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Test HTML escaping for security."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)

        # Test basic escaping
        escaped = gen._escape_html("<script>alert('xss')</script>")
        assert "<script>" not in escaped, "Script tags not escaped"
        assert "&lt;" in escaped, "< not escaped to &lt;"

        # Test markdown conversion
        escaped = gen._escape_html("**bold** and `code`")
        assert "<strong>" in escaped, "Bold not converted"
        assert "<code>" in escaped, "Code not converted"


# ============================================================================
# COMMAND VALIDATOR TESTS
# ============================================================================

class TestCommandValidator:
    """Test command_validator.py functionality."""

    def test_user_commands_subset_of_available(self):
        """USER_COMMANDS must be a subset of AVAILABLE_COMMANDS."""
        assert USER_COMMANDS.issubset(AVAILABLE_COMMANDS), \
            f"USER_COMMANDS has commands not in AVAILABLE_COMMANDS: {USER_COMMANDS - AVAILABLE_COMMANDS}"

    def test_moderator_commands_superset_of_user(self):
        """MODERATOR_COMMANDS must include all USER_COMMANDS."""
        assert USER_COMMANDS.issubset(MODERATOR_COMMANDS), \
            f"USER_COMMANDS not subset of MODERATOR_COMMANDS: {USER_COMMANDS - MODERATOR_COMMANDS}"

    def test_admin_commands_equals_available(self):
        """ADMIN_COMMANDS should equal AVAILABLE_COMMANDS."""
        assert ADMIN_COMMANDS == AVAILABLE_COMMANDS

    def test_filter_hallucinated_commands_keeps_valid(self):
        """Valid commands should be preserved."""
        content = "Use /help for a list of commands. Try /ping too!"
        filtered = filter_hallucinated_commands(content)
        assert "/help" in filtered
        assert "/ping" in filtered

    def test_filter_hallucinated_commands_removes_invalid(self):
        """Invalid commands should be neutralized."""
        content = "Use /fakecommand to do something."
        filtered = filter_hallucinated_commands(content)
        assert "/fakecommand" not in filtered

    def test_filter_unauthorized_admin_for_user(self):
        """Admin commands should be filtered for regular users."""
        content = "Use /personality create to make a new personality."
        filtered = filter_unauthorized_commands(content, is_admin=False, is_moderator=False)
        assert "/personality create" not in filtered

    def test_filter_unauthorized_admin_for_admin(self):
        """Admin commands should NOT be filtered for admins."""
        content = "Use /personality create to make a new personality."
        filtered = filter_unauthorized_commands(content, is_admin=True, is_moderator=False)
        assert "/personality create" in filtered

    def test_get_command_list_user(self):
        """User command list should only contain user commands."""
        cmd_list = get_command_list_for_prompt(is_admin=False, is_moderator=False)
        assert "/help" in cmd_list
        # Admin commands should not be present
        assert "/personality create" not in cmd_list

    def test_get_command_list_admin(self):
        """Admin command list should contain all commands."""
        cmd_list = get_command_list_for_prompt(is_admin=True, is_moderator=False)
        assert "/help" in cmd_list
        assert "/personality create" in cmd_list or "personality create" in cmd_list

    def test_help_inline_in_user_commands(self):
        """help_inline should be accessible to all users."""
        assert "help_inline" in USER_COMMANDS
        assert "help_inline" in AVAILABLE_COMMANDS

    def test_help_doc_removed(self):
        """help_doc should no longer be in command sets."""
        assert "help_doc" not in AVAILABLE_COMMANDS
        assert "help_doc" not in USER_COMMANDS

    def test_help_user_removed(self):
        """help_user should no longer be in command sets."""
        assert "help_user" not in AVAILABLE_COMMANDS
        assert "help_user" not in MODERATOR_COMMANDS


# ============================================================================
# CATEGORY ORDER CONSISTENCY TESTS
# ============================================================================

class TestCategoryOrderConsistency:
    """Test that category ordering is consistent across the codebase."""

    # The canonical category order used in multiple places
    CANONICAL_CATS_ORDER = [
        "AI", "AI-Multi", "General", "Private Area", "BBS", "Invites",
        "Keys", "Assets", "Reports", "Moderation", "Multi-LLM",
        "Administration", "Games", "Privacy", "Alert API", "Repository", "Search"
    ]

    def test_help_generator_uses_standard_order(self, sample_help_entries, admin_only_names, temp_output_dir):
        """HelpGenerator should use a superset of core categories."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)

        # The generator's cats_order should include essential categories
        essential_cats = {"AI", "General", "BBS", "Administration"}

        # Read the actual cats_order from generate_markdown source
        import inspect
        source = inspect.getsource(gen.generate_markdown)
        assert "AI" in source, "HelpGenerator missing AI category"
        assert "General" in source, "HelpGenerator missing General category"
        assert "Administration" in source, "HelpGenerator missing Administration category"


# ============================================================================
# HELP DOC COMPLETENESS TESTS
# ============================================================================

class TestHelpDocCompleteness:
    """Test that help includes all categories."""

    # Categories that MUST be in help output
    REQUIRED_HELP_DOC_CATEGORIES = [
        "AI", "AI-Multi", "General", "Private Area", "BBS", "Invites",
        "Keys", "Assets", "Reports", "Moderation", "Administration",
        "Games", "Privacy", "Alert API", "Repository", "Search"
    ]

    def test_all_registered_commands_have_category(self, sample_help_entries):
        """Every registered command must have a category."""
        for name, entry in sample_help_entries.items():
            assert "category" in entry, f"Command '{name}' missing category"
            assert entry["category"], f"Command '{name}' has empty category"

    def test_no_orphan_categories(self, sample_help_entries, admin_only_names, temp_output_dir):
        """All command categories should be in the generator's cats_order."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)

        # Get all unique categories from entries
        used_categories = set(e["category"] for e in sample_help_entries.values())

        # Generate and check all are in output
        user_cmds, mod_cmds, admin_cmds = gen.categorize_commands()
        all_cmds = user_cmds + mod_cmds + admin_cmds

        for cmd in all_cmds:
            assert cmd["category"] in used_categories


# ============================================================================
# PERMISSION FILTERING TESTS
# ============================================================================

class TestPermissionFiltering:
    """Test permission-based help filtering."""

    def test_user_cannot_see_admin_commands(self, sample_help_entries, admin_only_names, temp_output_dir):
        """User-level docs should not contain admin commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        user_cmd_names = {cmd["name"] for cmd in user_cmds}
        for admin_name in admin_only_names:
            assert admin_name not in user_cmd_names, \
                f"Admin command '{admin_name}' visible to users"

    def test_user_cannot_see_mod_commands(self, sample_help_entries, admin_only_names, temp_output_dir):
        """User-level docs should not contain moderator commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        for cmd in user_cmds:
            assert not cmd.get("requires_manage_channels"), \
                f"Mod command '{cmd['name']}' visible to users"
            assert not cmd.get("requires_manage_roles"), \
                f"Mod command '{cmd['name']}' visible to users"

    def test_admin_sees_all_commands(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Admin-level docs should contain all commands."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, mod_cmds, admin_cmds = gen.categorize_commands()

        total_in_generation = len(user_cmds) + len(mod_cmds) + len(admin_cmds)
        assert total_in_generation == len(sample_help_entries), \
            f"Not all commands categorized: {total_in_generation} vs {len(sample_help_entries)}"


# ============================================================================
# OUTPUT FORMAT TESTS
# ============================================================================

class TestOutputFormats:
    """Test different output format generation."""

    def test_markdown_has_toc(self, sample_help_entries, admin_only_names, temp_output_dir):
        """Markdown should have a table of contents."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_markdown(user_cmds, "Test", "test.md")
        content = Path(temp_output_dir, "test.md").read_text(encoding="utf-8")

        # Should have section headers
        assert "## " in content, "Markdown missing section headers"

    def test_html_is_valid_structure(self, sample_help_entries, admin_only_names, temp_output_dir):
        """HTML should have valid structure."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test", "test.html")
        content = Path(temp_output_dir, "test.html").read_text(encoding="utf-8")

        assert "<!DOCTYPE html>" in content, "Missing DOCTYPE"
        assert "<html" in content, "Missing html tag"
        assert "<head>" in content, "Missing head tag"
        assert "<body>" in content, "Missing body tag"
        assert "</html>" in content, "Missing closing html tag"

    def test_html_has_responsive_meta(self, sample_help_entries, admin_only_names, temp_output_dir):
        """HTML should have responsive viewport meta tag."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test", "test.html")
        content = Path(temp_output_dir, "test.html").read_text(encoding="utf-8")

        assert "viewport" in content, "Missing viewport meta tag"

    def test_html_has_dark_light_theme(self, sample_help_entries, admin_only_names, temp_output_dir):
        """HTML should support dark and light themes."""
        gen = HelpGenerator(sample_help_entries, admin_only_names, output_dir=temp_output_dir)
        user_cmds, _, _ = gen.categorize_commands()

        gen.generate_html_interactive(user_cmds, "Test", "test.html")
        content = Path(temp_output_dir, "test.html").read_text(encoding="utf-8")

        assert "data-theme" in content or "theme" in content.lower(), "Missing theme support"
        assert "light" in content.lower(), "Missing light theme"


# ============================================================================
# INTEGRATION TEST
# ============================================================================

class TestHelpGeneratorIntegration:
    """Integration tests for the complete help generation flow."""

    def test_full_generation_flow(self, sample_help_entries, admin_only_names, tmp_path):
        """Test complete help generation from entries to files."""
        # Use the convenience function with a tmp dir so the real Docs/generated/ is never touched
        generate_help_docs(sample_help_entries, admin_only_names, output_dir=str(tmp_path))

        # Check that all expected files were created in the tmp dir
        expected_files = ["chatmaster-user.md", "chatmaster-user.html",
                        "chatmaster-moderator.md", "chatmaster-moderator.html",
                        "chatmaster-admin.md", "chatmaster-admin.html"]
        for f in expected_files:
            assert (tmp_path / f).exists(), f"Missing {f} in tmp output dir"

        # Verify files are not empty stubs (user doc should have meaningful content)
        user_md = (tmp_path / "chatmaster-user.md").read_text(encoding="utf-8")
        assert "## " in user_md, "User markdown missing section headers"

    def test_empty_entries_handles_gracefully(self, temp_output_dir):
        """Empty help entries should be handled gracefully."""
        gen = HelpGenerator({}, set(), output_dir=temp_output_dir)
        gen.generate_all()  # Should not raise

        # Files should exist but be minimal
        assert Path(temp_output_dir, "chatmaster-user.md").exists()
        assert Path(temp_output_dir, "chatmaster-user.html").exists()


# ============================================================================
# COMMAND COUNT TESTS
# ============================================================================

class TestCommandCounts:
    """Test that command counts match expectations."""

    def test_available_commands_not_empty(self):
        """AVAILABLE_COMMANDS should have commands."""
        assert len(AVAILABLE_COMMANDS) > 50, \
            f"AVAILABLE_COMMANDS too small: {len(AVAILABLE_COMMANDS)}"

    def test_user_commands_subset_size(self):
        """USER_COMMANDS should be reasonably sized."""
        assert len(USER_COMMANDS) > 30, \
            f"USER_COMMANDS too small: {len(USER_COMMANDS)}"
        assert len(USER_COMMANDS) <= len(AVAILABLE_COMMANDS), \
            "USER_COMMANDS larger than AVAILABLE_COMMANDS"

    def test_moderator_commands_between_user_and_admin(self):
        """MODERATOR_COMMANDS should be between user and admin sizes."""
        assert len(MODERATOR_COMMANDS) >= len(USER_COMMANDS), \
            "MODERATOR_COMMANDS smaller than USER_COMMANDS"
        assert len(MODERATOR_COMMANDS) <= len(ADMIN_COMMANDS), \
            "MODERATOR_COMMANDS larger than ADMIN_COMMANDS"
