# Updating a running bot

How to move a deployed ChatMaster to a newer version: check, decide, back up,
update, test, restart, verify. Written for a person or an AI assistant to
follow. It covers a git clone that runs from a `.venv`; for Docker, rebuild the
image instead of steps 4 and 5.

Commands are for bash (Git Bash on Windows). `OLD` and `NEW` are version
numbers such as `0.41.4`. Set these two first, and again in any new shell:

```bash
PY=.venv/bin/python        # Windows: .venv/Scripts/python.exe
DB=bbs_app.sqlite3         # app.db_path in config.yaml
```

## Before the first update

Write these down somewhere git does not track, such as `CLAUDE.local.md` (it is
gitignored):

- how to stop, start and restart the bot (for example
  `sudo systemctl restart chatmaster`, or the Windows task that runs it)
- where the log is (`app.log_path` in `config.yaml`, default `bbs_app.log`)
- where the database is (`app.db_path`, default `bbs_app.sqlite3`)
- any local changes to tracked files, and why

## 1. Check

```bash
git fetch --tags origin
git status --short --branch
TAG=$(git describe --tags --abbrev=0 origin/main); echo "$TAG"
cat VERSION; git show "$TAG:VERSION"
git log --oneline HEAD.."$TAG"
```

- `TAG` is the newest release. If both versions are the same, the bot is up to
  date. Stop here. Commits on `main` after the tag belong to the next release.
- The bot rewrites `data/llm_models.json`, so a change there is normal. Any
  other change to a tracked file is a local change; step 4 says what to do.

## 2. Decide

```bash
git diff HEAD.."$TAG" -- CHANGELOG.md
git diff HEAD.."$TAG" -- config.example.yaml requirements.in
git diff --stat HEAD.."$TAG" -- requirements.txt
git diff --stat HEAD.."$TAG"
git diff HEAD.."$TAG" -- app/storage.py Docs/Instructions/db-schema.md
```

Look for:

- new settings, and whether this deployment needs anything but the default
- changed packages (step 4 builds them separately). A security fix can change
  `requirements.txt` alone.
- new or changed commands, Discord permissions or intents
- database changes, which make going back harder (see "Going back")

An AI assistant stops here, summarizes this, and waits for a yes that names
the version. If a newer version appears meanwhile, install the one that was
approved.

## 3. Back up

`backups/` is gitignored. Copy the database with SQLite's backup call, not
`cp`: the bot is still writing to it.

```bash
mkdir -p backups
chmod 700 backups
git rev-parse HEAD > backups/commit-vOLD.txt
[ -f config.yaml ] && cp config.yaml backups/config-vOLD.yaml
"$PY" -c "import pathlib, sqlite3, sys; s = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + '?mode=ro', uri=True); d = sqlite3.connect(sys.argv[2]); s.backup(d); print(d.execute('PRAGMA integrity_check').fetchone()[0], d.execute('SELECT COUNT(*) FROM llm_messages').fetchone()[0], 'messages')" "$DB" backups/bbs_app-vOLD.sqlite3
```

The last command must print `ok` and a message count that fits your bot. If it
prints an error, `DB` is wrong or you are in the wrong folder: fix that before
you go on.

These files can hold secrets and members' messages, including messages members
delete later. `chmod 700` keeps other users of the server out (on Windows, use the
folder's own permissions). Delete the files once the new version has proved itself.

## 4. Update the files

The running bot keeps its old code in memory until it restarts.

```bash
git restore data/llm_models.json
git merge --ff-only vNEW
```

`git restore` drops the model list the bot last downloaded. That is harmless: the
bot downloads it again.

If git refuses, stop and find out why. Don't force or reset. For a local change,
save it first (`git diff > backups/local-vOLD.patch`) and check whether the new
version already includes it. If it does, drop the change; if not, use
`git stash` before the merge and `git stash pop` after it.

If `requirements.txt` changed, build the packages in a new folder, so that the
running bot's are not touched:

```bash
python -m venv .venv-new
NEWPY=.venv-new/bin/python          # Windows: .venv-new/Scripts/python.exe
"$NEWPY" -m pip install -r requirements.txt
"$NEWPY" -m pip check
```

If `requirements.txt` did not change, use `NEWPY="$PY"` below.

Add a new setting to `config.yaml` only where the default is wrong for you, then
check that the file loads:

```bash
test -f config.yaml && "$NEWPY" -c "from app.config import AppConfig; AppConfig.load('config.yaml'); print('config ok')"
```

It must print `config ok`. Without the `test`, a missing `config.yaml` would pass,
because the bot then loads `config.example.yaml`. If you run without a
`config.yaml` on purpose, leave the `test` out.

## 5. Test

CI runs the full suite on Linux for every pull request. The useful local check
is the test files that changed, mostly on Windows. The test tools go in their own
folder, which keeps them out of the one the bot runs from:

```bash
python -m venv .venv-test
TESTPY=.venv-test/bin/python        # Windows: .venv-test/Scripts/python.exe
"$TESTPY" -m pip install -r requirements.txt
"$TESTPY" -m pip install -r requirements-dev.txt
```

Keep this folder if you like: the same commands bring it up to date next time. Then:

```bash
git diff --name-only --diff-filter=d "$(cat backups/commit-vOLD.txt)" HEAD -- 'tests/test_*.py' > backups/changed-tests.txt
[ -s backups/changed-tests.txt ] && xargs "$TESTPY" -m pytest -q < backups/changed-tests.txt
```

If a test fails, don't restart. Run it alone and find out whether the bot or the
test is wrong. The old version is still running, so there is no hurry.

## 6. Restart

If you built `.venv-new`, stop the bot, switch the folders, and start it again:

```bash
mv .venv .venv-vOLD
mv .venv-new .venv
```

Otherwise just restart it.

After a switch, `pip`, `pytest`, `activate` and the other scripts in the folder still
point at its old name. Use `.venv/bin/python -m pip` and so on. Before you switch,
check that your service starts the bot with the folder's Python
(`.venv/bin/python main.py`) and not through one of those scripts.

## 7. Verify

In the log, after the restart time:

- `Starting ChatMaster vNEW`
- `sync complete - N commands synced`
- `Bot connected as ... (ChatMaster vNEW)`
- no errors or tracebacks. The log file writes the level as `[ERROR]`. The console,
  and so `journalctl -u chatmaster --since "10 min ago"`, writes `ERROR` without
  brackets.

Then mention the bot in Discord and check that it answers. If commands changed,
reload Discord (Ctrl+R) to see them.

## Going back

Stop the bot, then:

```bash
git restore data/llm_models.json
git switch --detach "$(cat backups/commit-vOLD.txt)"
mv .venv .venv-vNEW && mv .venv-vOLD .venv     # only if you switched folders
```

Restore `backups/config-vOLD.yaml` if you changed the config. If the new version
changed the database, restore that too:

```bash
rm -f "$DB-wal" "$DB-shm"
cp backups/bbs_app-vOLD.sqlite3 "$DB"
```

Everything stored since the backup is lost, including deletions members asked
for, so those must be done again. `db-schema.md` names changes that older
versions must not run against.

Start the bot and verify as in step 7.

Leave the files like this until the next update. Then, just before step 4, run
`git restore data/llm_models.json` and `git switch main`. That puts the newer code
back on disk, so don't restart the bot between that and step 6.
