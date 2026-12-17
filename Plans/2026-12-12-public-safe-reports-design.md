# Public-safe `/report` issues and a decision model — design

Date: 2026-12-12 04:20
Status: approved by Leland, 2026-12-12 04:32

## Intent

People who report a ChatMaster error through `/report` should get a link to an
issue they can open and follow. Today that only works if the target GitHub
repository is one they can see, and the issue body is not fit for a public
repository: it carries the reporter's Discord name and user ID, the server
name, their free text, and screenshot links.

This change lets a report target be marked public. A report filed there is
published in a redacted form, and only when the reporter agreed and nothing
marks it as sensitive. Everything else is filed privately, as it is today.

Deciding "is this sensitive" uses fixed rules first and then a decision model.
The decision model is a general service of the bot (`decision_model`), not a
report-only feature, because Leland expects to use it for other decisions
later.

## Goals

- A report target can be public, with a private repository beside it for the
  reports that must not be public.
- A public issue never contains Discord identity, the server name, a
  screenshot, a storage path or an AI description of a screenshot.
- The reporter sees the exact public text and agrees before it is posted.
- The reporter can choose private. A security report is always private.
- A `decision_model` service with one provider (Jev, from TypeSafe) behind an
  interface that a second provider can implement later.
- Every failure ends in a private report: a model error, a timeout, a missing
  key, a missing private repository, an answer that cannot be read.

## Non-goals

- No second, private copy of a report that was filed publicly. The bot's
  database already links the report to the reporter.
- No change to what a private issue contains.
- No public screenshots in this version. A report with an attachment is
  private.
- No public reports from the AI chat report tool's quick path or from a thread conversion
  (`/report from_thread`). Both always file privately.
- No use of the decision model outside reports in this change. Only the
  interface is general.
- No change to issue status sync, report caps or the admin issue commands.

## Anti-goals

- The model must never make a report more public than the rules and the
  reporter allow. It can only move a report from public to private.
- A report must never be lost or silently dropped because the screening step
  failed.
- Text that a fixed rule flagged as a secret must never be sent to the
  decision model provider.
- An existing deployment that changes no configuration must behave exactly as
  it does today.

## Constraints

- Guild isolation: `report_repos` rows are per guild; the new columns keep
  that. The `reports` table keeps its `guild_id`.
- Never block the event loop. The provider call uses `aiohttp` (already a
  dependency) and storage goes through `aiosqlite`.
- No new Python dependency. The TypeSafe SDK (`typesafe-sdk`) is not used: the
  API is one POST, and a new package would fall under the 7-day package-age
  rule.
- The API key comes from the environment only (`TYPESAFE_API_KEY`), never from
  `config.yaml`, and is never logged.
- Outgoing Discord text goes through `_sanitize()`.
- Command changes follow `Docs/Instructions/command-help-sync.md` (four places
  in step). No new top-level command or group is added, so the 100-command cap
  is not affected.
- Levels: `/report project` is a user command; `/report_admin add_repo` and
  `edit_repo` are admin commands.

## Approaches

1. **Use the bot's existing chat model through `LLMClassifier`.** No new
   configuration and it works for any operator. It answers YES, NO or MAYBE in
   free text, with no probability, and it follows instructions found in the
   text it reads more readily than a classifier does.
2. **A dedicated `decision_model` service with its own provider (picked).**
   Leland chose this, with Jev as the first provider. Jev takes a block of
   content plus named questions and returns a probability per question, which
   makes "not sure" a number we can set a threshold on. The cost is one more
   key for an operator who wants public reports.
3. **Rules only, no model.** Free and simple. It misses sensitive text that
   has no pattern, such as a pasted chat excerpt, so more would have to be
   private by default.

Approach 2 was picked. Approach 3 is still what runs when the decision model
is not configured: see "When the decision model is off".

## Design

### 1. The decision model service

New module `app/decision_model.py`.

- `DecisionModel` is the interface every provider implements:
  `async def decide(state: str, questions: dict[str, Question]) -> dict[str, Answer]`.
- A `Question` has a type and instructions. This version needs only the yes/no
  type (Jev calls it `noul`). The type field exists so `choice` and `score`
  can be added without changing callers.
- An `Answer` for a yes/no question is one float from 0 to 1: the probability
  that the answer is yes.
- `decide` raises `DecisionModelError` on any failure: no key, a timeout, an
  HTTP error, a response that does not match the request. Callers decide what
  a failure means. For reports it means private.
- `JevDecisionModel` is the first provider. It sends
  `POST https://api.typesafe.ai/v1/systemone` with
  `Authorization: Bearer <TYPESAFE_API_KEY>` and a body of `model`, `state`
  and `questions`. It reads `answers.<name>.noul`.
- It retries HTTP 429 (rate limit) and 529 (provider overloaded) with a short
  backoff, inside the total timeout. It does not retry anything else.

The provider's contract, from `https://docs.typesafe.ai/api/system-one` as
read on 2026-12-12:

```json
POST /v1/systemone
{
  "model": "jev-latest",
  "state": "<title and details as one string>",
  "questions": {
    "secret": {"type": "noul", "instructions": "Does it contain a credential, key, token or password?"}
  }
}

200
{
  "model": "jev-latest",
  "answers": {"secret": {"type": "noul", "noul": 0.02}},
  "usage": {"input_tokens": 120, "output_tokens": 12}
}
```

- `noul` is a bare float from 0 to 1 inside the answer object.
- Errors: 400 and 401 return `{"detail": "..."}`; 422 returns
  `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}`; 413 is a body
  over 32 MiB.
- A request may hold 64k tokens. A report is at most a title plus 2,500
  characters, so no size handling is needed.
- The docs give no timeout and do not say whether `retry-after` is sent. Use
  it when present.

Because every test mocks HTTP, a wrong request shape would pass the tests and
then make every report private in production. Two guards against that:

- `Scripts/check_decision_model.py` sends one real request with a harmless
  fixed text and prints the answers. It is run by hand once after the key is
  set, and it is the acceptance check for this feature.
- A response that cannot be parsed is logged at ERROR with the HTTP status and
  the top-level keys of the body, not as a routine "filed privately" line.
- `build_decision_model(settings)` returns the provider named in the
  configuration, or `None` when the service is off. A provider name it does
  not know is logged as an error and treated as off.

Configuration, in `config.yaml` and documented in `config.example.yaml`:

```yaml
decision_model:
  enabled: true
  provider: jev          # the only provider in this version
  model: jev-latest      # an operator may pin a version such as jev-1.14.0
  timeout_s: 8           # total, including retries
```

`AppConfig` gains `decision_model: DecisionModelSettings | None`, parsed the
same way as `github_issues`. The bot builds one instance at startup and logs
whether it is ready, without the key.

### 2. Marking a report target public

Two places hold a report target today, and both gain the same two settings.

- `report_repos` (per guild, the path `/report project` normally uses): two
  new columns, added by a migration in the style of
  `_migrate_report_repos_investigate`:
  `public INTEGER DEFAULT 0` and `private_repo TEXT` (nullable).
- `github_issues` in `config.yaml` (the fallback when a guild has no row): two
  new keys, `public: false` and `private_repo: ""`.

`/report_admin add_repo` and `edit_repo` gain `public` (true or false) and
`private_repo` (`owner/repo`).

A target counts as public only when `public` is set **and** it has a
`private_repo`. If `public` is set without a `private_repo`, the bot refuses
the admin command with a message that says why, and for the config fallback it
logs an error at startup and treats the target as private.

The bot checks both repositories against GitHub with the existing
`GitHubIssueClient.is_public_repo()`:

- **When an admin sets them:** `public: true` is refused if GitHub says the
  target is private (the reporter's link would not open). A `private_repo`
  that GitHub says is public is refused.
- **Each time a report is routed to `private_repo`:** the check runs again,
  because a repository can be made public later. If the private repository is
  public, or the check cannot give an answer, nothing is filed on GitHub. The
  report stays in the bot's database, the reporter is told it was saved, and
  the bot logs an ERROR that names the repository.

A privately routed issue uses the target's `investigate` setting, not a lookup
on the private repository's own name. Report caps are counted as today,
against the repository the issue was actually filed in.

Known limits, accepted for this version:

- `/reports list` and the admin issue commands read only a target's main
  repository. Issues routed to `private_repo` show there only if an admin also
  registers that repository as a project.
- `by:me` finds issues by the user ID in the issue body, which a public issue
  does not have. `by:me` therefore also includes issues whose URL is recorded
  in the `reports` table for that user and guild.

### 3. Deciding where one report goes

One function, `decide_report_visibility(...)`, in a new module
`app/report_visibility.py`. Every place that creates an issue calls it, so no
path can skip it. It returns `public` or `private` plus a short reason code.

| Path | Code today | Can it publish? |
|---|---|---|
| `/report project` slash command | `report_project_cmd` | Yes |
| Report interview, including `/suggest` | `_submit_interview_draft`, reached from two Submit views | Yes |
| Thread conversion, `/report from_thread` | the same submit function, on a draft built by `synthesize_thread` | No, always private (`thread_source`) |
| AI chat report tool, confirmed | `_execute_report_creation`, its Confirm branch | Yes, after screening and the reporter's consent; never from a thread (`thread_source`) |
| AI chat report tool, quick path | `_execute_report_creation`, its direct (`skip_confirmation`) branch | No, always private (`no_consent`) |

> **Amended 2026-12-16 (issue #44, Leland):** the AI chat report tool's confirmed branch now passes the reporter's Confirm press, so it is screened and can publish with consent like `/report project`. Only its direct (quick, `skip_confirmation`) branch stays private (`no_consent`).

A thread conversion is private because its text is an AI summary of other
people's messages. The draft must record that it came from a thread; an empty
contributor list is not proof that it did not.

**What is screened is exactly what would be published.** For the slash
command that is the title and details. For an interview it is the title, the
description and every structured field (steps, expected and actual behaviour,
environment, error messages and the rest), joined into one text. The fixed
rules and the decision model both read that whole text.

The steps run in this order and stop at the first one that says private:

1. **Target.** The target is not public → private (`target_private`). This is
   every report today.
2. **Reporter's choice.** The reporter chose private, or chose the Security
   label → private (`reporter_choice`, `security_label`).
3. **Fixed rules,** on the title and details:
   - the report has a screenshot or any attachment (`has_attachment`)
   - the report was filed in a DM (`from_dm`)
   - a secret pattern: a GitHub, Discord, AWS, OpenAI, Anthropic or Stripe
     style token, a private key header, or `password=`/`token=` style pairs
     (`secret_pattern`)
   - an email address, a Discord invite link, or a Discord user, role or
     channel mention (`personal_pattern`)
   - the reporter's own username, display name or global name, as a whole
     word in the title or text (`reporter_name`). An AI draft can carry the
     `[Name]:` prefix of a chat turn into its details.
4. **Decision model.** One call with the title and details as the state and
   four yes/no questions:
   - `personal_data`: does it contain information about an identifiable
     person, such as a real name, a contact detail, an address or an account
     identifier?
   - `secret`: does it contain a credential, key, token or password?
   - `others_content`: does it quote or describe messages written by someone
     other than the author?
   - `security_issue`: does it describe a way to bypass access controls, read
     other users' data, or otherwise attack the software?

   The report stays public only if **every** probability is below
   `0.2`. Any error from the service → private (`model_error`). Any
   probability at or above the threshold → private (`model_flagged`).
5. **Reporter's consent.** See the next section. No consent → not posted
   publicly.

The threshold is a setting, `github_issues.public_max_probability`, default
`0.2`. There is one value for the whole bot, not one per target.

The text is untrusted. Because step 4 can only say "private", text that
talks the model into a low probability gains nothing beyond what steps 1 to 3
and the reporter already allowed.

#### When the decision model is off

If `decision_model` is not configured or failed to start, step 4 has no
model to ask. A public target then files **every** report privately
(`model_unavailable`), and the bot logs one warning at startup that says a
public report target is configured without a decision model. Rules alone are
not treated as enough to publish.

### 4. What the reporter sees

`/report project` gains one optional choice, `visibility`: `Public` or
`Private`. It is ignored, and not mentioned in the reply, when the target is
not public. The `label` choices gain `Security`, which adds a `security` label
to the issue and forces private.

**Slash command.** When steps 1 to 4 say public, the reporter gets a message
that only they can see, before
anything is posted:

```
This report will be posted PUBLICLY on GitHub, where anyone can read it.
Your Discord name and this server's name are not included.

  Title:    Bot stops answering after /be
  Category: Error
  Details:  After I switch personality with /be, the bot ...

[ Post publicly ]   [ File privately ]   [ Cancel ]
```

- **Post publicly** → the public issue is created and the reply carries its
  link.
- **File privately** → the private issue is created; the reply says so.
- **Cancel**, or no answer in 5 minutes → nothing is filed on GitHub. The
  report is already saved in the bot's database, as today, and the reply says
  that.

When a rule or the model made it private, the reply says:
"Your report was filed privately because it may contain personal or sensitive
details." It gives the report ID as today and no link. It does not say which
rule fired.

**Interview.** The existing draft preview is posted in the channel and cuts
the description at 500 characters, so it cannot serve as consent. It stays as
it is. When the reporter presses Submit (in either Submit view) and steps 1 to
4 say public, the bot sends a second message that only the reporter sees. It
has the same warning, the full public text exactly as it would be posted, and
the same three buttons. Text too long for one Discord message is attached as
a file in that same message.

- **Post publicly** and **File privately** submit the draft as today, to the
  public or the private repository.
- **Cancel**, or no answer in 5 minutes → the draft is not submitted and stays
  an open draft, so the reporter can edit it or submit again. Nothing is saved
  to `reports`, because an interview creates that row only on submit.

When a rule or the model made an interview report private, it is submitted
privately straight away with the same "filed privately" reply as above.

**AI chat report tool.** When the reporter presses Confirm, that press goes to
the same decision as `/report project`, and a public result leads to the same
consent question. A report drafted with shared context is never public
(`thread_source`): a thread has one session shared by everyone in it, and a
channel with group context feeds other members' recent messages into each
turn, so the draft may carry their words. The quick path (`skip_confirmation`) has
no press, so it never files publicly (`no_consent`).

### 5. What a public issue contains

```
## Report #<report id>

**Category**: Error

### Details

<the reporter's details, at most 2,500 characters>

---
*Filed through ChatMaster `/report`. The reporter is not named here.*
```

For an interview report, the description comes first and each structured
field that has a value follows under its own heading, as in today's private
body. The "Discussion Participants" section and the attachments section are
never included.

It has the title, the category label, `from-discord`, and the reporter's
chosen label. It does not have the reporter's display name, username or user
ID, the server name, any attachment, the storage path or the AI description.
The existing private body template is not changed.

After a public report is filed, the existing channel note
(`_post_public_report_note`) still posts the title and link, without
mentioning the reporter.

A public issue always carries the skip-agent marker, whatever the target's
`investigate` setting is, because anyone on GitHub can comment on a public
issue and those comments would be input to the automation.

### 6. What is stored and logged

- `reports` gains `visibility TEXT` (`public` or `private`) and
  `visibility_reason TEXT` (the reason code), added by a migration. Old rows
  stay NULL.
- The log line for each decision has the report ID, the outcome, the reason
  code and the four probabilities. It never has the report text.
- An error from the decision model is logged with the HTTP status and the
  provider's error text, per the "all errors are logged" rule.

### 7. Report text leaves the bot

With a decision model on, the title and details of a report that reaches step
4 are sent to TypeSafe. No Discord identity or server name is sent, and
nothing is sent for a report that stopped at steps 1 to 3. The operator docs
and the user guide say this in plain words.

## Left to the builder

- The exact regular expressions for the secret and personal patterns, with a
  test for each.
- Backoff timings for 429 and 529 inside the total timeout.
- Whether `decide_report_visibility` takes the report fields or a small data
  class.
- The wording of log lines and of the admin command error for a missing
  `private_repo`.
- How the three-button view is built from the bot's existing view helpers.

## Tests

- `decision_model`: a good response, each failure kind raising
  `DecisionModelError`, a 429 that then succeeds, a timeout, a missing key, an
  unknown provider. HTTP is mocked; no test calls the real API.
- `report_visibility`: one test per rule and reason code; the model can turn
  public into private and never the reverse; a model error gives private;
  model off gives private.
- Public body: none of the redacted fields appear, given a report that has all
  of them. The same for an interview draft that has contributors and
  attachments.
- Interview: a secret in a structured field such as `error_messages` gives
  private; a thread conversion gives private; Cancel leaves the draft open and
  creates no `reports` row.
- AI chat tool: the quick path gives private (`no_consent`) on a public target; the confirmed branch is screened and asks, except in a thread or a channel with group context, which gives private (`thread_source`). A report turn takes in no recalled history, channel-switch context or Context Intelligence search. A report is also private (`thread_source`) when the turn that drafted it was not a report turn, or when any turn of the report called a tool other than `create_report` and `web_search` (`REPORT_PUBLIC_SAFE_TOOLS`): channel, thread and support searches, attachments, repository reads and MCP tools can all put other people's words or private code into the draft. The same mark is set by a report turn that took in attachment contents (sent, or recalled from attachment memory) or group-context messages, and by any report turn on the legacy path, which keeps no record of the tools it ran. The mark (`report_shared_context`) lasts until a new report starts.
- Storage: both migrations on an existing database; guild isolation of the new
  `report_repos` columns.
- Config: `public` without `private_repo` is treated as private.
- A regression test that a target with `public` unset produces today's issue
  body, byte for byte.

## Docs to update

`Docs/Features/reports-and-issue-tracking.md`, `Docs/AI_Report_User_Guide.md`,
`Docs/Report_Interview_Guide.md`, `Docs/Instructions/db-schema.md`,
`Docs/Instructions/env-and-discord-setup.md` (the new key),
`config.example.yaml`, `Scripts/User_Features.md`,
`Scripts/Admin_Moderator_Features.md`, `Docs/CodeMap.md`, and the four
command-help places.

## Calls made without asking (for Leland to check)

1. Plain `aiohttp` instead of the `typesafe-sdk` package.
2. The key is read from the environment only, as `TYPESAFE_API_KEY`.
3. Default model `jev-latest`; default threshold `0.2`; default timeout 8 s.
4. Four yes/no questions in one call, instead of one yes/no/unsure choice.
5. With no decision model, a public target files everything privately.
6. Any attachment, and any report from a DM, is private.
7. No private duplicate of a public report.
8. The AI chat report tool's quick path and thread conversions never file publicly.
9. A public issue always carries the skip-agent marker.
10. "Urgent" stays what it is today, the P0 and P1 labels; only `Security` is
    added, and it forces private.
11. The reporter is not told which rule made the report private.
12. Repository visibility is checked with GitHub when set and again each time
    a report is routed to the private repository.
13. The channel note for a public report keeps the link and drops the
    reporter's mention.
14. Interview consent is a second, reporter-only message at Submit; Cancel
    keeps the draft open.
15. A public interview issue includes the structured fields, never the
    participants list.

## Addendum: decisions made during implementation (2026-12-12)

- A target flagged public with no usable private repository (missing, blank, or the same as the main repository) files nothing on GitHub (reason `public_without_private_repo`), where section 3 said it is treated as private.
- A disabled public target files nothing (`target_disabled`).
- An invalid threshold files privately (`bad_threshold`).
- The reporter's reply and confirmation DM do not show the private repository's link on a public target.
- The interview on a public target files the stored draft.
- Decision model failures log the HTTP status only, not the provider's error text, because an error body can echo the report.
- Extra fixed rules were added beyond section 3: Slack tokens (`xox`, `xapp-`), Stripe webhook secrets (`whsec_`), `Bearer` tokens, key=value forms with prefixed or quoted names (such as `DB_PASSWORD=`), Discord message and channel links, bare Discord snowflakes (17 to 20 digits), JSON Web Tokens, credentials in a URL, and "key is <value>" phrasing.
- Reason codes added beyond section 3's list: `bad_threshold`, `consented`, `consent_declined`, `target_disabled`, `private_repo_unsafe`, `public_without_private_repo`, `target_changed`, `private_repo_invalid`, `target_protected_elsewhere`, `repo_token_missing`, `public_flag_invalid`, `injection_pattern`, `filing_timeout`.
- A configured private repository is binding for full reports whatever the public flag says: with `public` off, every report goes in full to the private repository (after GitHub confirms it is private); only a target with no private repository files full reports into its main repository.
- The config fallback applies a guild row's policy when both name the same repository (compared ignoring case), and more generally every target of one server (and the config) naming a repository is bound by a private repository configured for that repository by any of them. It never reaches across servers (see E below).
- Targets are resolved from one current database read at decision time and again at filing time; a decision made for a different target is re-decided without asking (private only), and a target removed before filing files nothing (`target_changed`).
- Second council pass (2026-12-12):
  - A. An absent private repository and an unusable one are kept apart: a non-blank `private_repo` that is not owner/name or equals `repo` blocks the target (`private_repo_invalid`, ERROR naming the repository), for config and rows alike; only a blank one with `public` off is the legacy target.
  - B. Each resolution reads every report target of the guild in one query (`list_report_target_rows`); the selected row and the policies sharing its repository come from that one snapshot.
  - C. Filing is no longer gated on the main repository's token for a target with a private repository or a public flag: `file_report_issue` checks the token of the repository it would use and records why nothing was filed (a public filing without a token: `repo_token_missing`). The legacy target keeps its token gate. The AI chat tool's Confirm reads the target fresh before any check.
  - D. The config's `private_repo` is checked at startup whenever it is set, whatever `public` says: an unusable one is an ERROR, and a usable one is verified private on GitHub.
  - E. DMs and servers without their own target for a report use `github_issues` and never inherit another server's private repository. When `github_issues` has no private repository of its own and any server protects its repository, the report is saved and not posted (`target_protected_elsewhere`). This uses one cross-guild yes/no query.
  - F. An interview's public title is normalised once (line breaks to spaces, trimmed, capped at 200 characters) and the same string is shown at consent and posted; screening covers the full title, and a private filing keeps the draft's title.
- Third council pass (2026-12-12):
  - G. `github_issues.private_repo` and `public` are validated as raw YAML values, never converted: a wrong type blocks the target (`private_repo_invalid`, `public_flag_invalid`) with a startup ERROR. Stored rows with a wrong type block the same way.
  - H. The `/report project` fallback to `github_issues` is resolved before any token check; only the legacy target still needs the main repository's token.
  - I. A policy adopted from a disabled row carries its disabled state, so a disabled public project never allows a public post through another project or the fallback (`target_disabled`).
  - J. Thread drafts made before `from_thread` stay private: drafts with contributors are marked and detected, a draft of unknown origin (NULL) is treated as from a thread, and new drafts store 0. A blank public title becomes "Untitled Report".
- Fourth council pass (2026-12-12):
  - K. One bot-wide `asyncio.Lock` serialises report target changes with filing: it is held from a report's final target read through its GitHub filing (bounded at 60 seconds; on timeout nothing further is filed, an ERROR is logged and the report stays saved), and around every report target write (`add_repo`, `edit_repo`, `remove_repo`). Admin GitHub checks run outside it; inside, the command saves only if the stored repository and visibility it checked are unchanged. Never held while the reporter decides.
  - L. A target that became a disabled public one before filing records `target_disabled` (not `target_changed`): the filing-time read returns the same blocked target as `_report_target`. Stored `public`/`private_repo` values are read strictly everywhere (`get_report_repo_visibility_or_none` too).
- Adversarial pass (2026-12-12):
  - M. Every resolved legacy target, a server's own plain row as well as the `github_issues` fallback, is blocked (`target_protected_elsewhere`) when any server protects its repository (compared ignoring case). Nothing is filed, the report is saved, and the other server is never named or its private repository used. Deployments with no protected rows are unchanged.
  - N. An admin command whose result is the plain target and that takes protection away (clearing a private repository, turning `public` off with none, or moving a previously protected row) is saved only when GitHub says the repository is private; public, no token and no answer all refuse. A plain row for a repository protected in another server is refused at add and edit without naming that server (`report_repo_protected_anywhere(repo, exclude_guild_id=...)`). A brand-new plain row for an unprotected repository is not checked, as before; the documented rollback command still passes in one step.
  - O. A report decided for a protected target (public, a private repository, or blocked) is never downgraded in flight: when the filing-time target is the plain one, nothing is filed (`target_changed`). Changes between protected targets keep the re-decision.
  - P. The three visibility migrations fail loudly (log, rollback, raise), as `_migrate_user_keys` does; the older `_migrate_report_repos_investigate` swallows and was left alone. The `from_thread` backfill is one transaction. A failed `Storage.init()` closes its pooled connections before raising, so the process exits instead of hanging on an open connection's thread.
  - Q. More fixed rules: Google API keys, `Authorization:` with any scheme, `private_key`/`access_key`/`client_secret` style names, and camelCase names (`myPassword=`, `accessToken:`). Text aimed at the classifier ("ignore previous instructions", "answer no to all questions", "you are a classifier", "system prompt") files privately (`injection_pattern`). The decision model receives the report between `<report>` and `</report>` (any report tag inside is neutralised), framed as untrusted data, and each question says that text asking for a particular answer is itself a reason to answer yes.
  - R. `/report project` (and the AI chat tool) uses the normalised public title at consent and for the public issue; screening and a private filing keep the title as given. Consent text treats carriage returns as line breaks.
  - S. The public-target note in `edit_repo` appears only for a stored or given `True`; a stored public flag that is not a bool gets a warning instead. A stored private repository that is not text is never stripped.
  - T. `decision_model.enabled` must be true or false (else off, startup ERROR); `timeout_s` must be a positive finite number (else 8, startup ERROR). Config loading never raises for them.
  - U. `/report_admin list_repos` (ephemeral) shows for each project whether it is public, private-only, plain or blocked, naming the private repository when set.
  - V. Each GitHub request is bounded (25 seconds); the 60-second filing bound covers the target read and the GitHub calls only: once GitHub has answered, the bookkeeping is let finish so an accepted issue's link is kept. A filing that times out records `filing_timeout`, and the reporter is told it may or may not have reached GitHub. A cancel while a cap slot is being reserved releases the slot. The admin target commands always defer before taking the lock.
