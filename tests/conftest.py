"""Shared pytest configuration: keep real secrets out of the test process.

LITELLM_MODE must be set before any test module imports litellm. In its
default DEV mode, ``import litellm`` calls ``dotenv.load_dotenv()``, which
silently injects the repo's ``.env`` (DISCORD_TOKEN, API keys, ...) into
``os.environ`` for the whole pytest run — pytest imports every collected
test module up front, so one test file importing app.discord_client was
enough to make config tests read the real bot token instead of their
fixtures (and print it in assertion diffs). conftest.py is imported before
collection, so the guard here runs first.
"""

import os

import aiosqlite
import pytest

os.environ.setdefault("LITELLM_MODE", "PRODUCTION")

# aiosqlite connections run a non-daemon worker thread. Tests that forget
# (or fail before) closing their Storage/aiosqlite connections leave that
# thread parked in Connection.run() forever, and interpreter shutdown then
# blocks joining it — pytest prints its summary but the process never
# exits. Daemonize the worker threads under test so leaked connections
# can't wedge the run. (Production is unaffected; this file is test-only.)
_orig_conn_init = aiosqlite.Connection.__init__


def _daemonic_conn_init(self, *args, **kwargs):
    _orig_conn_init(self, *args, **kwargs)
    self.daemon = True


aiosqlite.Connection.__init__ = _daemonic_conn_init

_SECRET_ENV_VARS = (
    "DISCORD_TOKEN",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "SERPER_API_KEY",
    "GITHUB_TOKEN",
    "GITHUB_TOKEN_CL",
    "GITHUB_TOKEN_PE",
)


@pytest.fixture(autouse=True)
def _hermetic_secret_env(monkeypatch):
    """Strip real secrets from the environment for every test.

    Tests that need a token set their own via monkeypatch.setenv (e.g.
    test_env_token_override); nothing should ever see the developer's
    real credentials.
    """
    for var in _SECRET_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "public_probe: run app.tools._confirm_still_public for real (not stubbed)",
    )


@pytest.fixture(autouse=True)
def _public_probe_confirms(request, monkeypatch):
    """Stub app.tools._confirm_still_public (the live "still public?" check
    before a public row's cached or indexed content is returned) to confirm,
    so tests about other behavior make no GitHub request for it. Tests of
    the check itself carry the ``public_probe`` marker (PR #132 review)."""
    if request.node.get_closest_marker("public_probe"):
        return
    import app.tools as tools_mod

    async def _confirmed(repo_info, owner, repo):
        return None

    monkeypatch.setattr(tools_mod, "_confirm_still_public", _confirmed)


@pytest.fixture(autouse=True)
def _fresh_cost_audit_deletions(monkeypatch):
    """Each test starts with no /privacy delete recorded in app.cost_audit,
    whose deletion count and forgotten members are process state."""
    import app.cost_audit as cost_audit

    monkeypatch.setattr(cost_audit, "_deletions", 0)
    monkeypatch.setattr(cost_audit, "_forgotten", {})
    # No registry prices unless a test loads some: litellm's estimate is the
    # default, and nothing fetches prices over the network.
    import app.model_prices as model_prices

    monkeypatch.setattr(model_prices, "_prices", {})


@pytest.fixture(autouse=True, scope="session")
def _mention_guard_installed():
    """The @everyone/@here guard patches discord.py's payload builders, as the
    bot does at startup. Installed once for the whole run, so no test's
    outcome depends on which module was collected first (ops #175)."""
    from app import mention_guard

    mention_guard.install()
