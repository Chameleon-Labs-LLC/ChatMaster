"""Scripts/check_decision_model.py fails when the model flags ordinary reports."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_PATH = Path(__file__).parent.parent / "Scripts" / "check_decision_model.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_decision_model", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Model:
    def __init__(self, others_content_for):
        self.others_content_for = others_content_for

    async def decide(self, state, questions):
        oc = self.others_content_for(state)
        return {"personal_data": 0.05, "secret": 0.05, "security_issue": 0.05, "others_content": oc}


def _run(mod, monkeypatch, model):
    cfg = SimpleNamespace(decision_model=object(), github_issues=SimpleNamespace(public_max_probability=0.2))
    monkeypatch.setattr(mod.AppConfig, "load", staticmethod(lambda: cfg))
    monkeypatch.setattr(mod, "build_decision_model", lambda settings: model)
    import asyncio
    return asyncio.run(mod.main())


def test_check_fails_when_every_report_is_flagged(monkeypatch):
    mod = _load()
    assert _run(mod, monkeypatch, _Model(lambda state: 0.6)) == 1


def test_check_passes_when_only_quotes_are_flagged(monkeypatch):
    mod = _load()
    model = _Model(lambda state: 0.95 if "Alice wrote" in state else 0.05)
    assert _run(mod, monkeypatch, model) == 0


def test_check_fails_when_quotes_are_not_flagged(monkeypatch):
    mod = _load()
    assert _run(mod, monkeypatch, _Model(lambda state: 0.05)) == 1


def test_check_fails_when_the_model_errors(monkeypatch):
    class _Broken:
        async def decide(self, state, questions):
            raise RuntimeError("down")

    mod = _load()
    assert _run(mod, monkeypatch, _Broken()) == 1
