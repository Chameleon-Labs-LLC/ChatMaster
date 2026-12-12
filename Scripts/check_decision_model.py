#!/usr/bin/env python3
"""Smoke-check the decision model against the real API.

Usage:
    TYPESAFE_API_KEY=... python Scripts/check_decision_model.py
"""

import asyncio
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.config import AppConfig
from app.decision_model import DecisionModelError, Question, build_decision_model

# Placeholder until the report questions exist; a later task switches to them.
QUESTIONS = {"about_software": Question("Is this text about a problem with software?")}


async def main() -> int:
    cfg = AppConfig.load()
    model = build_decision_model(cfg.decision_model)
    if model is None:
        print("decision_model is not enabled in the config (or its provider is unknown)")
        return 1
    try:
        result = await model.decide("The bot stopped answering after I used /be.", QUESTIONS)
    except DecisionModelError as e:
        print(f"decision model error: {e}")
        return 1
    for name, probability in result.items():
        print(f"{name}: {probability:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
