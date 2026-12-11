#!/usr/bin/env python3
"""Scan help generator output and source for admin/mod commands leaking into user help.

Checks:
1. Parses all _add_help() calls from discord_client.py to extract command metadata
2. Simulates help_generator.categorize_commands() using command_validator sets
3. Scans generated user.md/html for commands that shouldn't be there
4. Reports mismatches
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLIENT = ROOT / "app" / "discord_client.py"
VALIDATOR = ROOT / "app" / "command_validator.py"
GENERATOR = ROOT / "app" / "help_generator.py"
USER_MD = ROOT / "Docs" / "generated" / "chatmaster-user.md"
USER_HTML = ROOT / "Docs" / "generated" / "chatmaster-user.html"


def parse_add_help_calls(source: str) -> list[dict]:
    """Extract all _add_help() calls and their keyword arguments."""
    entries = []
    pattern = re.compile(r'_add_help\s*\(', re.MULTILINE)

    for m in pattern.finditer(source):
        start = m.end()
        depth = 1
        pos = start
        while pos < len(source) and depth > 0:
            if source[pos] == '(':
                depth += 1
            elif source[pos] == ')':
                depth -= 1
            pos += 1
        block = source[start:pos - 1]

        entry = {}
        name_m = re.search(r'name\s*=\s*["\']([^"\']+)["\']', block)
        if name_m:
            entry["name"] = name_m.group(1)

        cat_m = re.search(r'category\s*=\s*["\']([^"\']+)["\']', block)
        entry["category"] = cat_m.group(1) if cat_m else "General"

        for flag in ["requires_manage_channels", "requires_manage_roles",
                     "requires_administrator", "requires_moderator"]:
            flag_m = re.search(rf'{flag}\s*=\s*(True|False)', block)
            entry[flag] = (flag_m.group(1) == "True") if flag_m else False

        if "name" in entry:
            entries.append(entry)

    return entries


def parse_admin_only_names(source: str) -> set[str]:
    """Extract admin_only_names set from discord_client.py."""
    m = re.search(r'admin_only_names\s*=\s*\{([^}]+)\}', source)
    if not m:
        return set()
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def parse_command_sets(source: str) -> tuple[set[str], set[str]]:
    """Parse USER_COMMANDS, MODERATOR_COMMANDS from command_validator.py."""
    user_cmds = set()
    mod_cmds = set()

    user_m = re.search(r'USER_COMMANDS:\s*Set\[str\]\s*=\s*\{(.*?)\}', source, re.DOTALL)
    if user_m:
        user_cmds = set(re.findall(r'"([^"]+)"', user_m.group(1)))

    mod_m = re.search(r'MODERATOR_COMMANDS:\s*Set\[str\]\s*=\s*USER_COMMANDS\s*\|\s*\{(.*?)\}', source, re.DOTALL)
    if mod_m:
        mod_cmds = user_cmds | set(re.findall(r'"([^"]+)"', mod_m.group(1)))
    else:
        mod_cmds = user_cmds.copy()

    return user_cmds, mod_cmds


def simulate_categorize(entries: list[dict], user_commands: set[str], mod_commands: set[str]):
    """Simulate help_generator.categorize_commands() using command_validator sets."""
    user_cmds = []
    mod_cmds = []
    admin_cmds = []

    for entry in entries:
        name = entry["name"]
        if name in user_commands:
            user_cmds.append(entry)
        elif name in mod_commands:
            mod_cmds.append(entry)
        else:
            admin_cmds.append(entry)

    return user_cmds, mod_cmds, admin_cmds


def check_code_uses_command_sets():
    """Check that help_generator and visible_for_role use command_validator sets."""
    gen_source = GENERATOR.read_text(encoding="utf-8")
    client_source = CLIENT.read_text(encoding="utf-8")
    issues = []

    # Check help_generator uses command sets
    if 'user_command_names' not in gen_source or 'mod_command_names' not in gen_source:
        issues.append("help_generator.py: Does NOT accept command_validator sets")

    cat_m = re.search(
        r'def categorize_commands.*?return user_cmds, moderator_cmds, admin_cmds',
        gen_source, re.DOTALL
    )
    if cat_m:
        block = cat_m.group(0)
        if 'user_command_names' not in block and 'mod_command_names' not in block:
            issues.append("help_generator.py: categorize_commands() does NOT use command_validator sets")

    # Check generate_help_docs call passes command sets
    call_m = re.search(r'generate_help_docs\(.*?\)', client_source, re.DOTALL)
    if call_m:
        call = call_m.group(0)
        if 'user_command_names' not in call and 'USER_COMMANDS' not in call:
            issues.append("discord_client.py: generate_help_docs() call does NOT pass command sets")

    # Check visible_for_role uses command sets
    visible_m = re.search(r'def visible_for_role.*?return name in _user_cmds', client_source, re.DOTALL)
    if not visible_m:
        # Try alternative patterns
        visible_m2 = re.search(r'def visible_for_role.*?USER_COMMANDS', client_source, re.DOTALL)
        if not visible_m2:
            issues.append("discord_client.py: visible_for_role() does NOT use command_validator sets")

    return issues


def scan_generated_user_file(filepath: Path, entries: list[dict],
                              user_commands: set[str], mod_commands: set[str]):
    """Scan a generated user file for admin/mod commands."""
    if not filepath.exists():
        return [f"  {filepath.name}: FILE NOT FOUND (will be regenerated on bot restart)"]

    content = filepath.read_text(encoding="utf-8")
    issues = []

    for entry in entries:
        name = entry["name"]
        # Check if this command appears in the user file
        if f"/{name}`" in content or f"/{name}<" in content or f"/{name}</div>" in content:
            reasons = []

            if name not in user_commands and name in mod_commands:
                reasons.append(f"MODERATOR-ONLY in command_validator")
            elif name not in user_commands and name not in mod_commands:
                reasons.append(f"ADMIN-ONLY (not in USER or MODERATOR sets)")

            if entry.get("requires_administrator"):
                reasons.append("requires_administrator=True")
            if entry.get("requires_moderator"):
                reasons.append("requires_moderator=True")

            if entry["category"] in ("Administration", "Moderation"):
                reasons.append(f"category='{entry['category']}'")

            if reasons:
                issues.append(f"  /{name}: {', '.join(reasons)}")

    return issues


def main():
    print("=" * 70)
    print("Help Level Scanner - Checking for admin/mod leaks into user help")
    print("=" * 70)

    client_source = CLIENT.read_text(encoding="utf-8")
    validator_source = VALIDATOR.read_text(encoding="utf-8")

    entries = parse_add_help_calls(client_source)
    admin_only_names = parse_admin_only_names(client_source)
    user_commands, mod_commands = parse_command_sets(validator_source)

    print(f"\nParsed {len(entries)} _add_help() entries")
    print(f"admin_only_names: {admin_only_names}")
    print(f"USER_COMMANDS: {len(user_commands)} commands")
    print(f"MODERATOR_COMMANDS: {len(mod_commands)} commands")

    # Check 1: Code uses command sets
    print("\n" + "-" * 70)
    print("CHECK 1: Code uses command_validator sets for categorization")
    print("-" * 70)
    code_issues = check_code_uses_command_sets()
    if code_issues:
        for issue in code_issues:
            print(f"  FAIL: {issue}")
    else:
        print("  OK: All code paths use command_validator sets")

    # Check 2: Simulate categorization
    print("\n" + "-" * 70)
    print("CHECK 2: Simulated categorization (using command_validator sets)")
    print("-" * 70)
    user_cmds, mod_cmds, admin_cmds = simulate_categorize(entries, user_commands, mod_commands)
    print(f"  User: {len(user_cmds)} commands")
    print(f"  Moderator: {len(mod_cmds)} commands")
    print(f"  Admin: {len(admin_cmds)} commands")

    # Verify no user commands have admin/mod indicators
    user_issues = []
    for cmd in user_cmds:
        name = cmd["name"]
        reasons = []
        if cmd.get("requires_administrator"):
            reasons.append("has requires_administrator=True flag")
        if cmd.get("requires_moderator"):
            reasons.append("has requires_moderator=True flag")
        if cmd["category"] in ("Administration",):
            reasons.append(f"category='{cmd['category']}'")
        if reasons:
            user_issues.append(f"  /{name}: {', '.join(reasons)}")

    if user_issues:
        print(f"\n  WARNING: User commands with admin/mod indicators (flag mismatch):")
        for issue in user_issues:
            print(issue)
    else:
        print("  OK: No user commands have conflicting admin/mod flags")

    # Check 3: Scan generated files (stale, from before fix)
    print("\n" + "-" * 70)
    print("CHECK 3: Scanning generated chatmaster-user.md (STALE - from last bot run)")
    print("-" * 70)
    md_issues = scan_generated_user_file(USER_MD, entries, user_commands, mod_commands)
    if md_issues:
        print(f"  Admin/mod commands found in chatmaster-user.md:")
        for issue in md_issues:
            print(issue)
        print(f"\n  NOTE: These will be fixed on next bot restart (regenerates files)")
    else:
        print("  OK: No admin/mod commands found in chatmaster-user.md")

    print("\n" + "-" * 70)
    print("CHECK 4: Scanning generated chatmaster-user.html (STALE - from last bot run)")
    print("-" * 70)
    html_issues = scan_generated_user_file(USER_HTML, entries, user_commands, mod_commands)
    if html_issues:
        print(f"  Admin/mod commands found in chatmaster-user.html:")
        for issue in html_issues:
            print(issue)
        print(f"\n  NOTE: These will be fixed on next bot restart (regenerates files)")
    else:
        print("  OK: No admin/mod commands found in chatmaster-user.html")

    # Check 5: _add_help entries not in any command_validator set
    print("\n" + "-" * 70)
    print("CHECK 5: _add_help entries not in AVAILABLE_COMMANDS")
    print("-" * 70)
    avail_m = re.search(r'AVAILABLE_COMMANDS:\s*Set\[str\]\s*=\s*\{(.*?)\}', validator_source, re.DOTALL)
    available_commands = set(re.findall(r'"([^"]+)"', avail_m.group(1))) if avail_m else set()

    missing = []
    for entry in entries:
        name = entry["name"]
        if name not in available_commands:
            missing.append(f"  /{name}")
    if missing:
        print(f"  {len(missing)} _add_help entries missing from AVAILABLE_COMMANDS:")
        for m in missing:
            print(m)
    else:
        print("  OK: All _add_help commands found in AVAILABLE_COMMANDS")

    # Summary
    print("\n" + "=" * 70)
    # Only count code issues and simulated user issues as real problems
    # (generated files are stale and expected to have issues until bot restart)
    real_issues = len(code_issues) + len(user_issues) + len(missing)
    if real_issues == 0:
        print(f"ALL CHECKS PASSED (code is correct)")
        if md_issues or html_issues:
            print(f"  Note: {len(md_issues) + len(html_issues)} stale file issues will resolve on bot restart")
        return 0
    else:
        print(f"ISSUES FOUND: {real_issues} code/config problems")
        return 1


if __name__ == "__main__":
    sys.exit(main())
