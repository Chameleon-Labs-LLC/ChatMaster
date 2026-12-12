# Public-Safe Reports and Decision Model Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a `/report` target be marked public so that a consenting reporter's report is posted there in redacted form, with fixed rules and a decision model (Jev) keeping anything sensitive private.

**Architecture:** Three new pure modules carry the logic so it can be tested without Discord: `app/decision_model.py` (provider interface plus the Jev HTTP client), `app/report_visibility.py` (rules, the decision function, the redacted body) and `app/report_filing.py` (choose the repository, re-check it, file the issue, record the outcome). `app/discord_client.py` only gathers inputs, shows the consent view and calls those modules from each of its four issue-creation paths.

**Tech Stack:** Python, discord.py, aiosqlite, aiohttp (existing dependencies only), pytest with `asyncio_mode = auto`.

**Spec:** `Plans/2026-12-12-public-safe-reports-design.md`. Read it first; this plan argues from it.

## Global Constraints

- No new Python dependency. The Jev client uses `aiohttp`; `typesafe-sdk` is not installed.
- The API key is read only from the environment variable `TYPESAFE_API_KEY`. It is never read from `config.yaml` and never logged.
- Never block the event loop: HTTP through `aiohttp`, storage through `aiosqlite`.
- Fail closed: a model error, a timeout, a missing key, a missing or unverifiable private repository, or an unreadable answer never results in a public issue.
- The decision model can only turn `public` into `private`.
- Text that a fixed rule flagged is never sent to the decision model.
- A deployment that sets none of the new options behaves exactly as before, including the issue body byte for byte.
- Guild isolation: every new query on `report_repos`, `reports` and `report_drafts` filters by `guild_id`.
- In `app/`, log through `logging`, never `print`. Log lines never contain report text.
- Outgoing Discord text goes through `_sanitize()`.
- Defaults from the spec: model `jev-latest`, timeout `8` seconds total, threshold `0.2`, consent timeout 5 minutes, details cap 2,500 characters.
- Help category is "Administration", never "Admin". No new top-level command or group.
- Work on branch `feat/public-safe-reports`, cut from `origin/main`. Use `git -C D:/Documents/Code/GitHub/ChatMaster ...`, never `cd`. Conventional Commits. Every commit message ends with the trailers `AI-Model: <the session's real model id>` and the Claude Code `Co-Authored-By` line.
- Per-task gate: lint the touched files, typecheck, and run that task's tests. The full suite and build run once, in Task 9.
- Run tests with `python -m pytest <path> -v` from the repo root, using the `.venv` interpreter on Windows.

## Review Focus

1. **The provider returns an answer that is not a usable probability** (a question missing from `answers`, a string, `NaN`, a value outside 0 to 1). Expected: treated as a failure, report filed privately. Test in Task 1.
2. **The private repository was made public after it was configured, or GitHub cannot be reached when a report is routed there.** Expected: nothing is filed on GitHub, the report stays in the database, the reporter is told it was saved. Test in Task 4.
3. **The reporter presses a consent button twice, or presses two different buttons quickly.** Expected: exactly one issue is filed. Test in Task 5.
4. **The public text is longer than one Discord message (2,000 characters).** Expected: the consent message still shows the complete text, as an attached file. Test in Task 5.
5. **The target does not create issues for this report's category, so no GitHub issue will be filed at all.** Expected: the reporter is not asked for consent and nothing is sent to the decision model. Test in Task 6.

---

## File Structure

| File | Responsibility |
|---|---|
| `app/decision_model.py` (new) | `DecisionModel` interface, `Question`, `DecisionModelError`, `JevDecisionModel`, `build_decision_model` |
| `app/report_visibility.py` (new) | Fixed rules, `decide_report_visibility`, screening text and redacted public bodies |
| `app/report_filing.py` (new) | `file_report_issue`: pick repository, re-check the private one, file, record visibility |
| `app/report_consent.py` (new) | `ReportConsentView` and the consent message builder |
| `app/config.py` | `DecisionModelSettings`; three new `GitHubIssuesSettings` fields |
| `app/storage.py` | Three migrations and the methods that read and write the new columns |
| `app/github_issues.py` | `repo_visibility()`, redacted `create_issue`, `security` label |
| `app/report_caps.py` | `create_capped_issue` gains `investigate_repo` and `force_skip_agent` |
| `app/report_notes.py` | Channel note without the reporter's mention |
| `app/discord_client.py` | Wiring in the four paths, the two admin commands, startup warnings, `by:me` |
| `Scripts/check_decision_model.py` (new) | One real request, run by hand |

---

### Task 1: The decision model service

**Files:**
- Create: `app/decision_model.py`, `Scripts/check_decision_model.py`, `tests/test_decision_model.py`
- Modify: `app/config.py` (next to `GitHubIssuesSettings`, and the parse block after `github_issues`), `config.example.yaml`, `tests/test_config.py`

**Interfaces:**
- Produces:
  ```python
  class DecisionModelError(Exception): ...

  @dataclass(frozen=True)
  class Question:
      instructions: str
      type: str = "noul"          # only "noul" is supported in this version

  class DecisionModel(Protocol):
      async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, float]: ...

  class JevDecisionModel:
      def __init__(self, *, model: str, timeout_s: float, api_key: str | None = None,
                   base_url: str = "https://api.typesafe.ai"): ...
      async def decide(self, state: str, questions: dict[str, Question]) -> dict[str, float]: ...

  def build_decision_model(settings: "DecisionModelSettings | None") -> DecisionModel | None
  ```
  ```python
  @dataclass
  class DecisionModelSettings:
      enabled: bool
      provider: str      # "jev"
      model: str         # default "jev-latest"
      timeout_s: float   # default 8
  ```
  `AppConfig.decision_model: DecisionModelSettings | None`.

- [ ] **Step 1: Write the failing tests** in `tests/test_decision_model.py`. Mock `aiohttp.ClientSession` the way `tests/test_report_caps.py` does (`monkeypatch.setattr(module.aiohttp, "ClientSession", ...)`). No test calls the real API.

  ```python
  QUESTIONS = {"secret": Question("Does it contain a credential?"),
               "personal_data": Question("Does it contain personal data?")}

  async def test_decide_returns_probability_per_question(...):
      # server replies 200 {"model": "jev-latest", "answers": {
      #   "secret": {"type": "noul", "noul": 0.02},
      #   "personal_data": {"type": "noul", "noul": 0.9}}, "usage": {...}}
      assert await model.decide("text", QUESTIONS) == {"secret": 0.02, "personal_data": 0.9}

  async def test_request_shape(...):
      # captured request: POST https://api.typesafe.ai/v1/systemone
      assert sent_headers["Authorization"] == "Bearer test-key"
      assert sent_json == {"model": "jev-latest", "state": "text", "questions": {
          "secret": {"type": "noul", "instructions": "Does it contain a credential?"},
          "personal_data": {"type": "noul", "instructions": "Does it contain personal data?"}}}

  @pytest.mark.parametrize("answers", [
      {"secret": {"type": "noul", "noul": 0.1}},                        # a question is missing
      {"secret": {"type": "noul", "noul": "high"}, "personal_data": {"type": "noul", "noul": 0.1}},
      {"secret": {"type": "noul", "noul": float("nan")}, "personal_data": {"type": "noul", "noul": 0.1}},
      {"secret": {"type": "noul", "noul": 1.5}, "personal_data": {"type": "noul", "noul": 0.1}},
      {"secret": {"type": "choice", "choice": "no"}, "personal_data": {"type": "noul", "noul": 0.1}},
  ])
  async def test_unusable_answer_raises(answers, ...):
      with pytest.raises(DecisionModelError): await model.decide("text", QUESTIONS)

  @pytest.mark.parametrize("status", [400, 401, 413, 422, 500])
  async def test_http_error_raises_without_retry(status, ...):   # exactly one request sent

  @pytest.mark.parametrize("status", [429, 529])
  async def test_retries_then_succeeds(status, ...):             # first reply `status`, second 200; two requests sent

  async def test_timeout_raises(...):          # session raises asyncio.TimeoutError -> DecisionModelError
  async def test_body_not_json_raises(...):
  async def test_missing_key_raises(monkeypatch):   # TYPESAFE_API_KEY unset -> DecisionModelError, no request sent
  async def test_key_never_in_logs_or_error(caplog, ...):  # "test-key" not in caplog.text nor str(error)
  async def test_empty_questions_raises(...):

  def test_build_returns_none_when_off():      # None settings, and enabled=False
  def test_build_unknown_provider_returns_none_and_logs_error(caplog):
  def test_build_jev():                        # provider "jev" -> JevDecisionModel
  ```
  In `tests/test_config.py`: `decision_model` absent → `cfg.decision_model is None`; `enabled: true` with no other keys → `provider == "jev"`, `model == "jev-latest"`, `timeout_s == 8`.

- [ ] **Step 2: Run** `python -m pytest tests/test_decision_model.py tests/test_config.py -v`. Expected: FAIL, module `app.decision_model` not found.

- [ ] **Step 3: Implement `app/decision_model.py`** with the signatures above.
  - Read the key with `os.environ.get("TYPESAFE_API_KEY")` at call time when `api_key` is None.
  - One `aiohttp.ClientTimeout(total=timeout_s)` covers the request and its retries. Retry only 429 and 529, at most twice, honouring `Retry-After` when present.
  - An answer is usable only if its `type` is `"noul"` and `noul` is a real number with `0 <= noul <= 1` (`bool` is not accepted).
  - An unparseable 200 is logged at ERROR with the status and the sorted top-level keys of the body.

- [ ] **Step 4: Add `DecisionModelSettings` to `app/config.py`**, parsed like `github_issues`, and a commented `decision_model:` block to `config.example.yaml` that names `TYPESAFE_API_KEY` and says report text is sent to TypeSafe.

- [ ] **Step 5: Write `Scripts/check_decision_model.py`.** It loads the config, builds the model, calls `decide("The bot stopped answering after I used /be.", <the four report questions from Task 3>)` and prints each name and probability. It exits 1 with the error text on `DecisionModelError`. `print` is allowed here: it is a script, not `app/`.

- [ ] **Step 6: Run** the Step 2 command. Expected: PASS.

- [ ] **Step 7: Commit** `feat: add decision model service with Jev provider`.

---

### Task 2: Storage and config for visibility

**Files:**
- Modify: `app/storage.py` (schema near lines 343, 391, 460; migrations next to `_migrate_report_repos_investigate`; methods near 2078–2200 and 2700–2800), `app/config.py` (`GitHubIssuesSettings`), `config.example.yaml`
- Test: `tests/test_storage_migration.py`, `tests/test_storage.py`, `tests/test_report_drafts.py`, `tests/test_config.py`

**Interfaces:**
- Produces, on `Storage`:
  ```python
  async def add_report_repo(self, *, guild_id, name, repo, categories=None,
                            public: bool = False, private_repo: str | None = None) -> int
  async def update_report_repo(self, guild_id, name, *, ..., public: bool | None = None,
                               private_repo: str | None = None, clear_private_repo: bool = False) -> bool
  async def get_report_repo_visibility(self, guild_id: int, name: str) -> tuple[bool, str | None]
      # (public, private_repo); (False, None) when the row does not exist
  async def set_report_visibility(self, report_id: int, visibility: str, reason: str) -> None
  async def list_user_report_issue_urls(self, guild_id: int, user_id: int) -> list[str]
  ```
  `update_report_draft(draft_id, from_thread=True)` is accepted, and `get_report_draft` (and every other method that builds a draft dict) returns `"from_thread": bool`.
- Produces, on `GitHubIssuesSettings`: `public: bool = False`, `private_repo: str = ""`, `public_max_probability: float = 0.2`.
- `get_report_repo` and `list_report_repos` keep their five-item tuples. Do not widen them: about ten call sites unpack them.

- [ ] **Step 1: Write the failing tests.**
  ```python
  async def test_migration_adds_visibility_columns(old_db):
      # build a database with the pre-change schema, open Storage on it
      # report_repos has columns public (default 0) and private_repo (NULL)
      # reports has visibility and visibility_reason (NULL on old rows)
      # report_drafts has from_thread (default 0)
  async def test_migrations_are_idempotent(storage):          # init twice, no error
  async def test_repo_visibility_roundtrip(storage):
      await storage.add_report_repo(guild_id=1, name="CM", repo="o/pub", public=True, private_repo="o/priv")
      assert await storage.get_report_repo_visibility(1, "CM") == (True, "o/priv")
  async def test_repo_visibility_default(storage):            # added without the new args -> (False, None)
  async def test_repo_visibility_is_guild_scoped(storage):    # guild 2 asking for guild 1's name -> (False, None)
  async def test_update_report_repo_sets_and_clears_private_repo(storage):
  async def test_set_report_visibility(storage):              # row has ("private", "model_flagged")
  async def test_list_user_report_issue_urls(storage):
      # only this guild, only this user, only rows with a URL
  async def test_draft_from_thread_flag(storage):             # default False; True after update
  ```
  Config: `github_issues` with no new keys → `public is False`, `private_repo == ""`, `public_max_probability == 0.2`. With `public: true` and no `private_repo` → parsed as given (the bot decides what that means in Task 8).

- [ ] **Step 2: Run** the four test files. Expected: FAIL.

- [ ] **Step 3: Implement.** Add the columns to the `CREATE TABLE` statements and three migrations in the style of `_migrate_report_repos_investigate` (`PRAGMA table_info`, then `ALTER TABLE ... ADD COLUMN`), called from the same place. Then the methods above.

- [ ] **Step 4: Run** the tests. Expected: PASS. Also run `python -m pytest tests/test_report_reliability.py tests/test_chat_report_flow.py -q` to confirm the unchanged tuples broke nothing.

- [ ] **Step 5: Update `Docs/Instructions/db-schema.md`** with the five new columns and their isolation column.

- [ ] **Step 6: Commit** `feat: store report target visibility and report outcome`.

---

### Task 3: The visibility decision

**Files:**
- Create: `app/report_visibility.py`, `tests/test_report_visibility.py`

**Interfaces:**
- Consumes: `DecisionModel`, `Question`, `DecisionModelError` from Task 1.
- Produces:
  ```python
  @dataclass(frozen=True)
  class ReportTarget:
      repo: str                     # owner/repo the target names
      public: bool
      private_repo: str | None
      @property
      def is_public(self) -> bool   # public and bool(private_repo)

  @dataclass(frozen=True)
  class VisibilityDecision:
      visibility: Literal["public", "private"]
      reason: str
      probabilities: dict[str, float]   # empty unless the model was asked

  REPORT_QUESTIONS: dict[str, Question]   # personal_data, secret, others_content, security_issue

  async def decide_report_visibility(
      *, target: ReportTarget, text: str,
      reporter_choice: Literal["public", "private"] | None,
      labels: Sequence[str], has_attachment: bool, from_dm: bool,
      from_thread: bool, can_ask_consent: bool,
      decision_model: DecisionModel | None, max_probability: float = 0.2,
  ) -> VisibilityDecision

  def screening_text(title: str, details: str | None) -> str
  def screening_text_for_draft(draft: dict) -> str
  def build_public_body(*, report_id: int, category: str, details: str | None) -> str
  def build_public_body_for_draft(*, report_id: int, draft: dict) -> str
  ```
- Reason codes, in the order the checks run. The first that applies wins:

  | Order | Reason | Condition |
  |---|---|---|
  | 1 | `target_private` | `not target.is_public` |
  | 2 | `thread_source` | `from_thread` |
  | 3 | `no_consent` | `not can_ask_consent` |
  | 4 | `reporter_choice` | `reporter_choice == "private"` |
  | 5 | `security_label` | any label equals `security`, case-insensitive |
  | 6 | `has_attachment` | `has_attachment` |
  | 7 | `from_dm` | `from_dm` |
  | 8 | `secret_pattern` | a secret pattern matches `text` |
  | 9 | `personal_pattern` | a personal pattern matches `text` |
  | 10 | `model_unavailable` | `decision_model is None` |
  | 11 | `model_error` | `decide` raised `DecisionModelError` |
  | 12 | `model_flagged` | any probability `>= max_probability` |
  | 13 | `eligible` | none of the above; `visibility == "public"` |

  `eligible` means "may be public if the reporter consents". Consent is the caller's step.

- [ ] **Step 1: Write the failing tests.** One test per row of the table, each asserting both `visibility` and `reason`, plus:
  ```python
  async def test_model_not_called_when_a_rule_fires(spy_model):
      # text containing "ghp_" + 36 chars -> reason secret_pattern, spy_model.calls == 0
  async def test_model_not_called_for_private_target(spy_model): ...
  async def test_model_gets_screening_text_and_four_questions(spy_model):
      assert set(spy_model.questions) == {"personal_data", "secret", "others_content", "security_issue"}
  async def test_threshold_is_inclusive(fake_model):   # a probability of exactly 0.2 -> model_flagged
  async def test_just_below_threshold_is_eligible(fake_model):   # all 0.19 -> eligible
  async def test_public_requires_private_repo():       # public=True, private_repo=None -> target_private

  # Build every fake secret at runtime from pieces (prefix + "a" * n), never as one
  # literal: the pre-commit secret scan blocks a commit that contains a token-shaped
  # string, and this repo forbids scanner suppressions. One case per shape:
  #   GitHub token (ghp_ + 36), Slack bot token (xoxb- + digits + letters),
  #   AWS access key ID (AKIA + 16), OpenAI key (sk- + 40), Anthropic key (sk-ant- + 40),
  #   Stripe live key (sk_live_ + 24), a PEM private key header line,
  #   a "password" assignment, an "api_key" assignment,
  #   a Discord bot token (three dot-separated base64 parts of 24, 6 and 27 characters).
  @pytest.mark.parametrize("text", _fake_secrets())
  async def test_secret_patterns(text): ...            # reason == "secret_pattern"

  @pytest.mark.parametrize("text", [
      "mail me at sam@example.com", "join discord.gg/abc123", "https://discord.com/invite/abc",
      "ask <@123456789012345678>", "see <#123456789012345678>", "ping <@&123456789012345678>",
  ])
  async def test_personal_patterns(text): ...          # reason == "personal_pattern"

  @pytest.mark.parametrize("text", [
      "The bot stops answering after /be", "Error 500 when I run /repo search",
      "version 0.23.2 on Windows 11", "it says token expired",
  ])
  async def test_plain_text_is_not_flagged_by_rules(text): ...   # reaches the model

  def test_public_body_exact():
      assert build_public_body(report_id=7, category="error", details="It broke.") == (
          "## Report #7\n\n**Category**: Error\n\n### Details\n\nIt broke.\n\n---\n"
          "*Filed through ChatMaster `/report`. The reporter is not named here.*\n")
  def test_public_body_caps_details_at_2500(): ...
  def test_public_body_for_draft_has_fields_not_people():
      # draft with description, fields{steps_to_reproduce:[...], error_messages:"..."},
      # contributors[{display_name:"Sam",...}], attachments[{filename:"a.png","url":"https://cdn...","s3_uri":"s3://b/k"}]
      # body contains the description and each field's heading and value
      # body contains none of: "Sam", "Discussion Participants", "a.png", "cdn", "s3://", "Reported by"
  def test_screening_text_for_draft_includes_every_field():
      # title, description and each fields value (list items too) all appear
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_visibility.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.** The four question texts are the ones in the spec, section 3, step 4. Field headings in `build_public_body_for_draft` come from `CATEGORY_TEMPLATES` in `app/report_interview.py`, in `priority_order`, as `format_draft_for_github` does.

- [ ] **Step 4: Run** the tests. Expected: PASS.

- [ ] **Step 5: Commit** `feat: decide report visibility with rules and the decision model`.

---

### Task 4: Filing to the right repository

**Files:**
- Create: `app/report_filing.py`, `tests/test_report_filing.py`
- Modify: `app/github_issues.py` (`create_issue` at 133, `is_public_repo` at 566, `USER_LABELS` at 50), `app/report_caps.py` (`create_capped_issue` at 103), `app/report_notes.py` (`format_public_report_note` at 62)
- Test: `tests/test_report_caps.py`, `tests/test_report_public_note.py`

**Interfaces:**
- Consumes: `ReportTarget` (Task 3); `Storage.set_report_visibility` (Task 2).
- Produces:
  ```python
  # github_issues.py
  async def repo_visibility(self) -> Literal["public", "private", "unknown"]
      # "unknown" for not configured, any non-200, or any exception
  async def is_public_repo(self) -> bool          # unchanged result: repo_visibility() == "public"
  async def create_issue(self, *, ..., skip_agent: bool = False, redacted: bool = False) -> str | None
      # redacted=True: the issue body is `body` exactly, plus the skip-agent marker when skip_agent

  # report_caps.py
  async def create_capped_issue(storage, client, *, guild_id, user_id, report_id=None,
                                investigate_repo: str | None = None,
                                force_skip_agent: bool = False, **issue_kwargs)
      # the investigable lookup uses investigate_repo or client.repo

  # report_notes.py
  def format_public_report_note(*, ..., name_reporter: bool = True) -> str

  # report_filing.py
  @dataclass(frozen=True)
  class FilingResult:
      url: str | None
      cap_notice: str | None
      filed_in: Literal["public", "private", "none"]
      client: GitHubIssueClient | None      # the client used, for the channel note

  async def file_report_issue(
      storage, *, target: ReportTarget, visibility: Literal["public", "private"], reason: str,
      guild_id: int | None, user_id: int, report_id: int,
      private_issue_kwargs: dict,     # today's create_issue kwargs, full identity
      public_title: str, public_body: str, category: str, extra_labels: list[str] | None,
  ) -> FilingResult
  ```
- Behaviour of `file_report_issue`:

  | `visibility` | `target.is_public` | Files in | Body | Skip-agent |
  |---|---|---|---|---|
  | `public` | True | `target.repo` | `public_body`, `redacted=True` | always |
  | `private` | True | `target.private_repo`, only if `repo_visibility() == "private"` | `private_issue_kwargs` | per `investigate_repo=target.repo` |
  | `private` | False | `target.repo` | `private_issue_kwargs` | as today |
  | `public` | False | never: raise `ValueError` | | |

  It always calls `storage.set_report_visibility(report_id, visibility, reason)`. When the private repository is `public` or `unknown`, it files nothing, logs an ERROR naming the repository, records reason `private_repo_unsafe`, and returns `filed_in="none"`.

- [ ] **Step 1: Write the failing tests.**
  ```python
  async def test_public_filing_uses_redacted_body_and_skip_agent(...):
      # the body GitHub received == public_body + "\n[skip-agent]\n"; no "Reporter", no server name
  async def test_private_filing_on_public_target_goes_to_private_repo(...):
  async def test_private_repo_that_is_public_files_nothing(...):       # filed_in == "none", reason stored "private_repo_unsafe"
  async def test_private_repo_unknown_files_nothing(...):              # GitHub 500 on the visibility call
  async def test_private_filing_inherits_target_investigate(...):
      # target row has investigate=0, private repo has no row -> body has the skip-agent marker
  async def test_private_target_is_unchanged(...):                     # same call create_capped_issue gets today
  async def test_public_visibility_on_private_target_raises(...):
  async def test_visibility_recorded(...):
  async def test_cap_hit_returns_notice_and_files_nothing(...):

  # test_report_caps.py
  async def test_create_issue_body_unchanged_without_redacted(...):
      # exact body string today's template produces for fixed inputs; guards "byte for byte"
  # test_report_public_note.py
  def test_note_without_reporter():   # name_reporter=False -> the mention string is absent, the link is present
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_filing.py tests/test_report_caps.py tests/test_report_public_note.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement** the signatures above. Add `"security"` to `USER_LABELS`. `file_report_issue` builds its own `GitHubIssueClient(repo=...)` per call.

- [ ] **Step 4: Run** the tests. Expected: PASS.

- [ ] **Step 5: Commit** `feat: file reports to the public or private repository`.

---

### Task 5: The consent view

**Files:**
- Create: `app/report_consent.py`, `tests/test_report_consent.py`

**Interfaces:**
- Produces:
  ```python
  ConsentChoice = Literal["public", "private", "cancel", "timeout"]

  def build_consent_message(*, title: str, category: str, public_body: str
                            ) -> tuple[str, discord.File | None]
      # text <= 2,000 characters; when the whole preview does not fit, the text holds
      # the warning and the title, and the file "public-report.md" holds the full public_body

  class ReportConsentView(discord.ui.View):
      def __init__(self, *, owner_id: int, timeout: float = 300): ...
      choice: ConsentChoice | None        # set once; later presses are ignored
      async def wait_for_choice(self) -> ConsentChoice    # "timeout" when the view times out
  ```
  Buttons, in order: "Post publicly" (primary), "File privately" (secondary), "Cancel" (danger). The message starts with the exact line `This report will be posted PUBLICLY on GitHub, where anyone can read it.` followed by `Your Discord name and this server's name are not included.`

- [ ] **Step 1: Write the failing tests.**
  ```python
  def test_short_message_has_no_file():          # body of 300 chars -> file is None, body appears in text
  def test_long_message_attaches_full_text():    # body of 5,000 chars -> len(text) <= 2000, file bytes == body
  def test_message_starts_with_public_warning():
  async def test_first_press_wins():             # press public then private -> choice == "public"
  async def test_other_user_cannot_press():      # interaction.user.id != owner_id -> choice stays None, ephemeral refusal sent
  async def test_timeout_gives_timeout():
  async def test_buttons_disabled_after_choice():
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_consent.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.** Follow the pattern of the existing views in `app/discord_client.py` (for example `SubmitView` near line 19152) for disabling buttons and editing the message.

- [ ] **Step 4: Run** the tests. Expected: PASS.

- [ ] **Step 5: Commit** `feat: add reporter consent view for public reports`.

---

### Task 6: Wire `/report project`

**Files:**
- Modify: `app/discord_client.py` — `__init__` near line 805 (build the decision model), `report_project_cmd` at 4857–5230 (both the per-guild branch at 5147 and the config fallback at 5169)
- Test: `tests/test_report_project_visibility.py` (new), following the mocking in `tests/test_discord_client_regressions.py`

**Interfaces:**
- Consumes: everything from Tasks 1–5.
- Produces, on the bot: `self.decision_model: DecisionModel | None` and
  ```python
  async def _report_target(self, guild_id: int | None, project: str | None) -> ReportTarget
      # per-guild row -> its repo and get_report_repo_visibility();
      # otherwise the github_issues config (repo, public, private_repo)
  ```
  Later tasks use both.

- [ ] **Step 1: Write the failing tests.**
  ```python
  async def test_private_target_flow_unchanged(...):       # no consent view, same create_issue kwargs as before
  async def test_eligible_report_asks_then_posts_publicly(...):
      # consent "public" -> one issue in the public repo with the redacted body; reply contains its URL
  async def test_consent_private_files_in_private_repo(...):
  async def test_consent_cancel_files_nothing(...):        # reports row exists; reply says it was saved, not filed
  async def test_consent_timeout_files_nothing(...):
  async def test_visibility_private_option_skips_model(...):   # decision model spy not called
  async def test_security_label_forces_private(...):
  async def test_screenshot_forces_private(...):
  async def test_flagged_report_reply(...):
      # reply contains "Your report was filed privately because it may contain personal or sensitive details."
      # and does not contain the reason code
  async def test_category_not_filed_skips_consent_and_model(...):
      # target categories ["error"], report category "suggestion" -> no consent view, model spy not called
  async def test_public_note_does_not_name_reporter(...):
  async def test_config_fallback_target_can_be_public(...):
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_project_visibility.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - Add the optional `visibility` choice (`Public` → `"public"`, `Private` → `"private"`) and the `Security` label choice (value `security`).
  - After the report row is saved and before any GitHub call: if an issue will be created for this category, call `decide_report_visibility` with `can_ask_consent=True`, `from_thread=False`, `from_dm=interaction.guild is None`, `has_attachment=screenshot is not None`, `text=screening_text(title, details)`. Pass `max_probability=self.cfg.github_issues.public_max_probability` when the `github_issues` block exists, otherwise the default `0.2`; Task 7's calls do the same.
  - `eligible` → send `build_consent_message(...)` with `ReportConsentView` as an ephemeral follow-up and wait. `public` → file public with reason `consented`. `private` → file private with reason `reporter_choice`. `cancel` or `timeout` → file nothing, `set_report_visibility(report_id, "private", "consent_declined")`.
  - Replace both existing `create_capped_issue` calls with one `file_report_issue` call.
  - Pass `name_reporter=False` to the channel note when `filed_in == "public"`.
  - Log one INFO line per decision: report ID, outcome, reason, probabilities.

- [ ] **Step 4: Run** the tests, then `python -m pytest tests/test_discord_client_regressions.py tests/test_report_reliability.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** `feat: public-safe filing for /report project`.

---

### Task 7: Wire the interview, thread and AI chat paths

**Files:**
- Modify: `app/discord_client.py` — `_submit_interview_draft` at 19202, its two callers (`SuggestSubmitView` at 5473, `SubmitView` at 19152), `report_from_thread_cmd` at 5762, `_execute_report_creation` at 3261 (both branches, near 3504 and 3693)
- Test: `tests/test_report_interview_visibility.py` (new), `tests/test_chat_report_flow.py`

**Interfaces:**
- Consumes: Tasks 1–6, including `self._report_target` and `self.decision_model`.
- Produces:
  ```python
  async def _submit_interview_draft(self, draft, user, channel=None, *,
                                    visibility: Literal["public", "private"] = "private",
                                    reason: str = "target_private") -> str
  async def _submit_interview_with_consent(self, interaction: discord.Interaction, draft: dict) -> str
      # decides, asks when eligible, then calls _submit_interview_draft; both Submit views call this
  ```

- [ ] **Step 1: Write the failing tests.**
  ```python
  async def test_interview_eligible_asks_then_posts_publicly(...):
      # the issue body == build_public_body_for_draft(...) + skip-agent marker
  async def test_interview_cancel_keeps_draft_active(...):
      # draft status still "active"; no reports row created; reply says the draft was kept
  async def test_interview_timeout_keeps_draft_active(...):
  async def test_secret_in_structured_field_is_private(...):
      # fields["error_messages"] holds a fake GitHub token (built at runtime) -> filed in the private repo, model spy not called
  async def test_interview_with_attachment_is_private(...):
  async def test_thread_conversion_is_private(...):
      # report_from_thread_cmd sets from_thread; submit -> private repo, reason "thread_source"
  async def test_thread_conversion_private_even_with_no_contributors(...):
  async def test_chat_tool_confirmed_branch_is_private_on_public_target(...):   # reason "no_consent"
  async def test_chat_tool_direct_branch_is_private_on_public_target(...):
  async def test_interview_private_target_unchanged(...):
  async def test_only_owner_can_submit_still_holds(...):
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_interview_visibility.py tests/test_chat_report_flow.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `_submit_interview_with_consent` runs the ownership check first, then decides **before** the draft is claimed with `transition_draft_status`, so Cancel and timeout leave the draft `active` and create no `reports` row.
  - The public body needs the report ID, which exists only after `create_report`. Show the consent preview with `report_id=0` rendered as `Report #(assigned on filing)`, and build the real body inside `_submit_interview_draft`.
  - In `_submit_interview_draft`, replace the `create_capped_issue` call with `file_report_issue`.
  - `report_from_thread_cmd` calls `update_report_draft(draft_id, from_thread=True)` right after it creates the draft.
  - Both branches of `_execute_report_creation` call `decide_report_visibility(..., can_ask_consent=False)` and then `file_report_issue`. Their existing confirm view is not changed.

- [ ] **Step 4: Run** the tests, then `python -m pytest tests/test_report_interview.py tests/test_report_drafts.py tests/test_interview_report_alert.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** `feat: public-safe filing for interview, thread and chat reports`.

---

### Task 8: Admin commands, startup checks, `by:me`, help and docs

**Files:**
- Modify: `app/discord_client.py` — `add_repo` near 6733, `edit_repo` near 6874, startup near 805, the `by:me` filter in the report list command (find it with `grep -n "by:me\|by_me" app/discord_client.py`), `_add_help()`; `app/command_validator.py`; `Scripts/generate_help_docs.py`; `Scripts/User_Features.md`; `Scripts/Admin_Moderator_Features.md`
- Modify docs: `Docs/Features/reports-and-issue-tracking.md`, `Docs/AI_Report_User_Guide.md`, `Docs/Report_Interview_Guide.md`, `Docs/Instructions/env-and-discord-setup.md`
- Test: `tests/test_report_admin_visibility.py` (new)

**Interfaces:**
- Consumes: `Storage` methods from Task 2; `GitHubIssueClient.repo_visibility` from Task 4.

- [ ] **Step 1: Write the failing tests.**
  ```python
  async def test_add_repo_public_requires_private_repo(...):          # refused, nothing stored
  async def test_add_repo_public_refused_when_github_says_private(...):
  async def test_add_repo_private_repo_refused_when_github_says_public(...):
  async def test_add_repo_refused_when_visibility_unknown(...):       # GitHub unreachable -> refused, says to try again
  async def test_add_repo_public_ok(...):                             # stored as (True, "o/priv")
  async def test_edit_repo_can_turn_public_off(...):
  async def test_edit_repo_private_repo_same_as_repo_refused(...):
  async def test_startup_warns_public_target_without_decision_model(caplog, ...):
  async def test_startup_error_config_public_without_private_repo(caplog, ...):
      # and _report_target for the fallback then has is_public False
  async def test_by_me_includes_issues_from_reports_table(...):
      # an issue whose body lacks the user ID but whose URL is in reports for this user and guild is listed
  ```

- [ ] **Step 2: Run** `python -m pytest tests/test_report_admin_visibility.py -v`. Expected: FAIL.

- [ ] **Step 3: Implement.** Both admin commands gain `public: bool | None` and `private_repo: str | None`. Level: admin, unchanged. Refusal messages say which repository failed which check. At startup, check every guild's public targets lazily (on first use) rather than calling GitHub for all guilds at boot; the config fallback is checked at boot.

- [ ] **Step 4: Update the four help places** per `Docs/Instructions/command-help-sync.md` for `/report project` (user), `/report_admin add_repo` and `/report_admin edit_repo` (admin). Run `python Scripts/generate_help_docs.py`. Expected: exits 0 with no validation errors.

- [ ] **Step 5: Update the docs** listed above. The user guide and the operator setup page each state, in plain words, that with a decision model on, a report's title and details are sent to TypeSafe, without the reporter's Discord identity or the server name, and that nothing is sent for a report a fixed rule already made private.

- [ ] **Step 6: Run** the tests. Expected: PASS.

- [ ] **Step 7: Commit** `feat: admin controls and docs for public report targets`.

---

### Task 9: Branch finish

- [ ] **Step 1: Run the full suite:** `python -m pytest -q`. Expected: all pass.
- [ ] **Step 2: Lint and typecheck** with the commands in `justfile` (`just check`). Expected: clean.
- [ ] **Step 3: Refresh `Docs/CodeMap.md`** with the `update-code-map` skill (four new modules, changed line counts).
- [ ] **Step 4: Run the scanners the repo requires before a PR** (`gitleaks`, `pip-audit` or `osv-scanner`, Snyk Code because app source changed) and sweep Dependabot. Record what ran.
- [ ] **Step 5: Commit** any fixes, run the review council on the committed branch, and open a draft PR. The PR body carries a `## Release notes` section with `Release: minor` and user-facing bullets, the list of what was scanned, and this boundary: **the Jev request shape is verified only against mocks until someone with a key runs `python Scripts/check_decision_model.py`.**
- [ ] **Step 6: Add a runbook item for Leland** (`runbook add`): set `TYPESAFE_API_KEY` on the server, run `python Scripts/check_decision_model.py`, then mark the ChatMaster target public with `/report_admin edit_repo`, giving `Chameleon-Labs-LLC/ChatMaster-ops` as the private repository.
