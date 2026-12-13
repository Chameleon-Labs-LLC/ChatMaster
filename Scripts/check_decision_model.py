#!/usr/bin/env python3
"""Check the decision model against the real API, through the same screening
the bot uses for a public report target.

An ordinary report must be allowed public and a report quoting another person
must be kept private. Exit code 0 only when both hold, so a key that works
but a question that flags every report (as happened before this check) fails the check.

Usage:
    TYPESAFE_API_KEY=... python Scripts/check_decision_model.py
"""

import asyncio
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.config import AppConfig
from app.decision_model import build_decision_model
from app.report_visibility import ReportTarget, decide_report_visibility

# (label, report text, expected visibility, expected reason). The reason is
# checked too: a quoting report kept private by a model error proves nothing.
SAMPLES = [
    ("ordinary", "Add a dark mode toggle\nThe help page is hard to read at night. A dark theme would help.",
     "public", "eligible"),
    ("ordinary", "Bot crashes on /search with an empty query\nRunning /search with no text gives an error.",
     "public", "eligible"),
    ("quotes others", "Bot was rude\nAlice wrote: 'this bot is useless' and Bob replied 'agreed, it lied to me'.",
     "private", "model_flagged"),
]


async def main() -> int:
    cfg = AppConfig.load()
    model = build_decision_model(cfg.decision_model)
    if model is None:
        print("decision_model is not enabled in the config (or its provider is unknown)")
        return 1
    gi = getattr(cfg, "github_issues", None)
    threshold = gi.public_max_probability if gi else 0.2
    target = ReportTarget(repo="example/public", public=True, private_repo="example/private")
    ok = True
    for label, text, expected, reason in SAMPLES:
        decision = await decide_report_visibility(
            target=target, text=text, reporter_choice=None, labels=[], has_attachment=False,
            from_dm=False, from_thread=False, can_ask_consent=True, decision_model=model,
            max_probability=threshold,
        )
        scores = ", ".join(f"{n} {p:.2f}" for n, p in decision.probabilities.items())
        good = decision.visibility == expected and decision.reason == reason
        ok &= good
        print(f"{'ok  ' if good else 'FAIL'} {label}: {decision.visibility} ({decision.reason}) {scores}")
    print(f"threshold {threshold}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
