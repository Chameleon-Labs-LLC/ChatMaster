---
name: chatup
description: Check a deployed ChatMaster for a newer version, summarize what changed, ask whether to update, and if yes back up, update, test, restart and verify it. Use when the user types /chatup or asks whether their bot has updates.
---

# chatup: update a deployed ChatMaster

Follow `Docs/Instructions/update-deployment.md` in this repository. This file
only adds how to work with the user.

1. Read the deployment's own notes first (`CLAUDE.local.md`, if there is one) for
   how to restart the bot and where its log and database are. If you can't find
   the restart method, ask. Don't guess it.
2. Do steps 1 and 2 of the guide. They change nothing in the deployment. If
   there is nothing new, say so and stop.
3. Summarize, conclusion first: the current and new version, what changed in
   plain words, and what it means for this deployment (settings, packages,
   commands, Discord permissions, database, local changes).
4. Ask whether to update to that exact version. Do nothing more without a yes.
5. Do steps 3 to 7. Stop and report if the merge is refused, a test fails, or
   the bot doesn't come back. Don't force, reset or skip a step.
6. Report the old and new version, the test counts, when the bot reconnected, and
   anything you did not check.

Never print tokens, API keys or values from `config.yaml`. Changing Discord
permissions, deleting backups and going back to an old version each need their
own yes. Never commit or push from the deployment.
