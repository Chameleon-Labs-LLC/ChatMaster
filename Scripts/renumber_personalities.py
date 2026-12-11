#!/usr/bin/env python3
"""RETIRED: one-time migration that renumbered personality profile IDs 2-7 to 1-6.

This script has already been applied and must not be run again. Its table
rebuild predates the current ``personality_profiles`` schema: it copied only
eight legacy columns, so re-running it would silently destroy
``model_override``, ``temperature``, ``search_method``, ``enable_search``,
``enable_tools``, ``deleted``, and ``deleted_at`` on every profile.

The file is kept for historical reference only. If personality IDs ever need
remapping again, write a new, fully transactional migration that preserves
every column and runs ``PRAGMA foreign_key_check`` before committing.
"""
import sys

RETIRED_MESSAGE = (
    "renumber_personalities.py is retired and intentionally disabled.\n"
    "It was a one-time migration (personality IDs 2-7 -> 1-6) that predates the\n"
    "current personality_profiles schema; running it now would destroy the\n"
    "model_override, temperature, search_method, enable_search, enable_tools,\n"
    "deleted, and deleted_at columns. See this file's docstring for details."
)


def main() -> None:
    sys.exit(RETIRED_MESSAGE)


if __name__ == "__main__":
    main()
