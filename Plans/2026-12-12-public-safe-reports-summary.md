# Public-safe reports: implementation summary

Date: 2026-12-12 10:30. Pull request: https://github.com/Chameleon-Labs-LLC/ChatMaster/pull/12
Design: `2026-12-12-public-safe-reports-design.md` (its addendum lists every change made during review). Plan: `2026-12-12-public-safe-reports-plan.md`.

## What was built

A `/report` issue can be filed in a project's public GitHub repository in redacted form (title, category, description and fields; no reporter name, user ID, server or attachments). It is posted publicly only when an admin flagged the target public and named a private repository, the fixed rules find nothing, the decision model (Jev / TypeSafe, behind `app/decision_model.py`) scores it below `public_max_probability`, and the reporter agrees in an ephemeral consent message. Everything else files privately or stays saved without posting.

New modules: `app/decision_model.py`, `app/report_visibility.py`, `app/report_filing.py`, `app/report_consent.py`, `Scripts/check_decision_model.py`. `app/report_filing.py:file_report_issue` is the only place the bot creates a report issue.

## Rules that came out of review

- A configured private repository is binding for full reports whatever the `public` flag says.
- An invalid `private_repo` or `public` value blocks the target; nothing is filed.
- DMs and other servers never inherit a server's private repository; a plain project or fallback pointing at a repository protected elsewhere files nothing.
- A protected project cannot be downgraded onto a public repository, by command or mid-report.
- Thread-converted drafts and drafts that predate the migration are private-only.
- Filing and report-target changes share one lock; a filing is bounded at 60 seconds and each GitHub request at 25.

## How it was verified

- Eight plan tasks, each built by a subagent and reviewed against the plan; one whole-branch review.
- Review council: five ordinary passes and one adversarial pass; every finding fixed and each fix round re-reviewed. The fixes for the adversarial pass were re-reviewed by one independent reviewer, not by the council.
- Full suite on the final code: 2919 passed, 2 skipped, 3 failed (`tests/test_pdf_extraction.py`: `pypdf` not installed locally), 1 deselected (a test that hangs on Windows on `main` too).

## Not verified

- The Jev / TypeSafe API has only been exercised against mocks. Run `python Scripts/check_decision_model.py` with a key before relying on public posting.
- No end-to-end run against Discord or GitHub.

## Follow-ups

- The camelCase `…Key` / `…Token` rule and the "system prompt" phrase rule force some ordinary reports private on public targets; tune them once real reports show the hit rate.
- `/report_admin list_repos` shows a project's stored policy, not the effective one.
- Interview submissions to a non-public target still file the Submit-button snapshot, not the stored draft (older behaviour, unchanged here).
- `tests/test_conversation_history_dedupe.py` is flaky under load; `tests/test_storage_migration.py::TestDuplicateLinks::test_get_similar_threads_finds_reverse_direction` hangs on Windows.
- `ChatMaster-ops/AGENTS.md` repeats the multi-guild isolation rule and does not yet list the second exception (`Storage.report_repo_protected_anywhere`).
- Older migrations in `app/storage.py` still log and continue on failure; only the three new ones fail fast.
