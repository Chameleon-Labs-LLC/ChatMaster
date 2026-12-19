"""Token and cost auditing (issue 10)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import cost_audit as CA
from app.config import _cost_audit_settings
from app.storage import Storage


@pytest.fixture
async def store(tmp_path):
    s = Storage(str(tmp_path / "usage.sqlite3"))
    await s.init()
    yield s
    await s.close_all_connections()


def _usage(prompt=10, completion=20, **extra):
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                           total_tokens=prompt + completion, **extra)


async def _add(store, *, scope=1, user=7, channel=5, feature="chat", model="m1", total=30, cost=0.01):
    await store.record_llm_usage(
        scope_id=scope, channel_id=channel, user_id=user, feature=feature, provider="p", model=model,
        prompt_tokens=total // 3, completion_tokens=total - total // 3, total_tokens=total,
        cost_usd=cost, price_source="litellm" if cost is not None else None,
    )


# ── the row built from a litellm call ─────────────────────────────────────

def test_usage_row_takes_tokens_cost_and_scope():
    scope = CA.UsageScope(scope_id=1, channel_id=5, user_id=7, feature="chat")
    row = CA.usage_row(
        {"model": "gpt-x", "custom_llm_provider": "openai", "response_cost": 0.5, "call_type": "acompletion"},
        SimpleNamespace(usage=_usage(
            prompt_tokens_details=SimpleNamespace(cached_tokens=4),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=6),
        )),
        scope,
    )
    assert row == {
        "scope_id": 1, "channel_id": 5, "user_id": 7, "feature": "chat", "provider": "openai",
        "model": "gpt-x", "prompt_tokens": 10, "completion_tokens": 20, "cached_tokens": 4,
        "reasoning_tokens": 6, "total_tokens": 30, "cost_usd": 0.5, "price_source": "litellm",
    }


def test_usage_row_without_a_price_keeps_the_tokens():
    row = CA.usage_row({"model": "new-model"}, SimpleNamespace(usage=_usage()), CA.UsageScope())
    assert row["cost_usd"] is None and row["price_source"] is None and row["total_tokens"] == 30
    assert (row["scope_id"], row["user_id"], row["feature"]) == (0, 0, "background")


@pytest.mark.parametrize("response", [
    SimpleNamespace(usage=None), SimpleNamespace(), None, SimpleNamespace(usage=_usage(0, 0)),
])
def test_no_usage_means_no_row(response):
    assert CA.usage_row({"model": "m"}, response, CA.UsageScope()) is None


def test_embedding_calls_are_their_own_feature_and_bad_cost_is_dropped():
    row = CA.usage_row(
        {"model": "embed", "call_type": "aembedding", "response_cost": "oops"},
        {"usage": {"prompt_tokens": 12, "total_tokens": 12}},
        CA.UsageScope(1, 2, 3, "chat"),
    )
    assert row["feature"] == "embedding" and row["cost_usd"] is None and row["total_tokens"] == 12
    negative = CA.usage_row({"model": "m", "response_cost": -1}, SimpleNamespace(usage=_usage()), CA.UsageScope())
    assert negative["cost_usd"] is None


# ── attribution ───────────────────────────────────────────────────────────

async def test_scope_follows_tasks_started_in_it_and_not_others():
    seen = {}

    async def child(name):
        await asyncio.sleep(0)
        seen[name] = CA.current_scope()

    async def turn(user):
        CA.set_usage_scope(scope_id=1, channel_id=2, user_id=user, feature="chat")
        CA.set_usage_feature("report")
        await asyncio.create_task(child(user))

    await asyncio.gather(asyncio.create_task(turn(10)), asyncio.create_task(turn(11)))
    assert seen[10] == CA.UsageScope(1, 2, 10, "report")
    assert seen[11] == CA.UsageScope(1, 2, 11, "report")
    assert CA.current_scope() == CA.UsageScope()  # nothing leaked into this task
    with CA.usage_scope(scope_id=None, channel_id=None, user_id=3, feature="command"):
        assert CA.current_scope() == CA.UsageScope(0, 0, 3, "command")
    assert CA.current_scope() == CA.UsageScope()


async def test_a_real_litellm_call_is_recorded_for_the_turn(store):
    import litellm

    assert CA.install(store) is True
    assert CA.install(store) is True  # a second install replaces the first
    try:
        assert sum(type(c).__name__ == "UsageRecorder" for c in litellm.callbacks) == 1
        CA.set_usage_scope(scope_id=42, channel_id=5, user_id=7, feature="chat")
        await litellm.acompletion(
            model="gpt-4o", messages=[{"role": "user", "content": "hi"}], mock_response="hello there")
        for _ in range(100):
            rows = await store.llm_usage_rows(scope_id=42)
            if rows:
                break
            await asyncio.sleep(0.05)
    finally:
        CA.uninstall()
    (row,) = rows
    assert row[1:5] == ("42", "5", "7", "chat") and row[6] == "gpt-4o"
    assert row[11] > 0 and row[12] is not None and row[13] == "litellm"
    assert not any(type(c).__name__ == "UsageRecorder" for c in litellm.callbacks)
    # litellm copied the recorder into its own lists on the call; it is gone
    # from those too, so nothing is recorded after an uninstall.
    for name in CA._CALLBACK_LISTS:
        assert not any(type(c).__name__ == "UsageRecorder" for c in getattr(litellm, name, None) or []), name
    await litellm.acompletion(
        model="gpt-4o", messages=[{"role": "user", "content": "again"}], mock_response="ok")
    await asyncio.sleep(0.3)
    assert len(await store.llm_usage_rows(scope_id=42)) == 1


async def test_concurrent_litellm_calls_keep_their_own_scopes(store):
    """Two turns in different servers on one loop: each call is recorded for
    its own turn. Fails if litellm stops running callbacks in a copy of the
    caller's context (council review of PR 81)."""
    import litellm

    assert CA.install(store) is True

    async def turn(scope, user):
        CA.set_usage_scope(scope_id=scope, channel_id=scope + 1, user_id=user, feature="chat")
        await litellm.acompletion(
            model="gpt-4o", messages=[{"role": "user", "content": f"hi {user}"}],
            mock_response="hello")

    try:
        await asyncio.gather(
            asyncio.create_task(turn(100, 7)), asyncio.create_task(turn(200, 8)),
            asyncio.create_task(turn(100, 7)), asyncio.create_task(turn(200, 8)))
        for _ in range(100):
            a = await store.llm_usage_rows(scope_id=100)
            b = await store.llm_usage_rows(scope_id=200)
            if len(a) == 2 and len(b) == 2:
                break
            await asyncio.sleep(0.05)
    finally:
        CA.uninstall()
    assert [r[1:4] for r in a] == [("100", "101", "7")] * 2
    assert [r[1:4] for r in b] == [("200", "201", "8")] * 2


async def test_a_call_in_flight_after_privacy_delete_is_written_without_the_user():
    rows = []

    class Store:
        async def record_llm_usage(self, **kwargs):
            rows.append(kwargs)

    recorder = CA.make_recorder(Store())
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    with CA.usage_scope(scope_id=1, channel_id=2, user_id=4321, feature="chat"):
        CA.forget_user(4321)
        await recorder.async_log_success_event({"model": "m"}, usage, None, None)
    assert (rows[0]["scope_id"], rows[0]["user_id"], rows[0]["channel_id"]) == (1, 0, 0)


async def test_a_call_started_after_privacy_delete_is_attributed_again():
    """The deletion blanks only calls already in flight; the member's later
    use is theirs (council review of 9b5803d)."""
    rows = []

    class Store:
        async def record_llm_usage(self, **kwargs):
            rows.append(kwargs)

    recorder = CA.make_recorder(Store())
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    with CA.usage_scope(scope_id=1, channel_id=2, user_id=4321, feature="chat"):
        in_flight = CA.current_scope()
    CA.forget_user(4321)
    with CA.usage_scope(scope_id=1, channel_id=3, user_id=4321, feature="chat"):
        await recorder.async_log_success_event({"model": "m"}, usage, None, None)
        with CA.usage_scope(scope_id=1, channel_id=3, user_id=5555, feature="chat"):
            await recorder.async_log_success_event({"model": "m"}, usage, None, None)
    token = CA._scope.set(in_flight)
    try:
        await recorder.async_log_success_event({"model": "m"}, usage, None, None)
    finally:
        CA._scope.reset(token)
    assert [(r["user_id"], r["channel_id"]) for r in rows] == [(4321, 3), (5555, 3), (0, 0)]


async def test_shutdown_waits_for_a_write_and_stops_later_ones():
    """A callback litellm queued before shutdown must not write after
    storage closes (council review of 9b5803d)."""
    rows, gate, entered = [], asyncio.Event(), asyncio.Event()

    class Store:
        async def record_llm_usage(self, **kwargs):
            entered.set()
            await gate.wait()
            rows.append(kwargs)

    assert CA.install(Store())
    recorder = CA._installed
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    first = asyncio.create_task(recorder.async_log_success_event({"model": "m"}, usage, None, None))
    await entered.wait()
    stopping = asyncio.create_task(CA.shutdown(timeout=5))
    await asyncio.sleep(0)
    assert not stopping.done()  # waits for the write in progress
    gate.set()
    await asyncio.gather(first, stopping)
    await recorder.async_log_success_event({"model": "m"}, usage, None, None)
    assert len(rows) == 1 and CA._installed is None


async def test_shutdown_does_not_hang_on_a_stuck_write(caplog):
    gate, entered = asyncio.Event(), asyncio.Event()

    class Store:
        async def record_llm_usage(self, **kwargs):
            entered.set()
            await gate.wait()

    assert CA.install(Store())
    recorder = CA._installed
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    stuck = asyncio.create_task(recorder.async_log_success_event({"model": "m"}, usage, None, None))
    await entered.wait()
    with caplog.at_level("WARNING", logger="app.cost_audit"):
        await CA.shutdown(timeout=0.05)
    assert recorder.closed and "still running at shutdown" in caplog.text
    gate.set()
    await stuck


async def test_a_write_checked_before_a_delete_cannot_land_after_it():
    """The recorder passes the check, then its write is held; a deletion runs
    meanwhile. No row may keep the user once both finish."""
    rows, gate, entered = [], asyncio.Event(), asyncio.Event()

    class Store:
        async def record_llm_usage(self, **kwargs):
            entered.set()
            await gate.wait()
            rows.append(dict(kwargs))

        async def anonymize_llm_usage_user(self, user_id):
            for r in rows:
                if r["user_id"] == user_id:
                    r["user_id"] = r["channel_id"] = 0

    store = Store()
    recorder = CA.make_recorder(store)
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    with CA.usage_scope(scope_id=1, channel_id=2, user_id=9876, feature="chat"):
        write = asyncio.create_task(
            recorder.async_log_success_event({"model": "m"}, usage, None, None))
    await entered.wait()
    delete = asyncio.create_task(CA.forget_and_anonymize(store, 9876))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(write, delete)
    assert [r["user_id"] for r in rows] == [0]


async def test_a_failed_write_never_raises(caplog):
    class Broken:
        async def record_llm_usage(self, **kwargs):
            raise RuntimeError("database is locked")

    recorder = CA.make_recorder(Broken())
    with caplog.at_level("WARNING"):
        await recorder.async_log_success_event({"model": "m"}, SimpleNamespace(usage=_usage()), None, None)
    assert any("Could not record model usage" in r.getMessage() for r in caplog.records)


# ── storage: isolation, grouping, retention ───────────────────────────────

async def test_reads_are_isolated_by_server(store):
    await _add(store, scope=1, user=7, cost=0.10)
    await _add(store, scope=1, user=8, cost=0.20, model="m2")
    await _add(store, scope=2, user=7, cost=5.00)

    calls, _p, _c, total, cost, unpriced = await store.llm_usage_totals(scope_id=1)
    assert (calls, total, unpriced) == (2, 60, 0) and cost == pytest.approx(0.30)
    assert {r[3] for r in await store.llm_usage_rows(scope_id=1)} == {"7", "8"}
    assert all(r[1] == "1" for r in await store.llm_usage_rows(scope_id=1))
    assert [r[0] for r in await store.llm_usage_summary(scope_id=1, group_by="user")] == ["8", "7"]
    # Only an explicit None (a bot admin in a DM) reads across servers.
    assert (await store.llm_usage_totals(scope_id=None))[0] == 3
    assert (await store.llm_usage_totals(scope_id=3))[0] == 0


async def test_grouping_filters_and_unpriced_calls(store):
    await _add(store, model="m1", cost=0.10, feature="chat")
    await _add(store, model="m1", cost=None, feature="report")
    await _add(store, model="m2", cost=None, user=9)

    by_model = {r[0]: r for r in await store.llm_usage_summary(scope_id=1, group_by="model")}
    assert by_model["m1"][1] == 2 and by_model["m1"][5] == pytest.approx(0.10) and by_model["m1"][6] == 1
    assert by_model["m2"][5] is None and by_model["m2"][6] == 1
    assert {r[0] for r in await store.llm_usage_summary(scope_id=1, group_by="feature")} == {"chat", "report"}
    (day,) = await store.llm_usage_summary(scope_id=1, group_by="day")
    assert len(day[0]) == 10 and day[1] == 3
    assert (await store.llm_usage_totals(scope_id=1, user_id=9))[0] == 1
    assert (await store.llm_usage_totals(scope_id=1, model="m1"))[0] == 2
    assert (await store.llm_usage_totals(scope_id=1, start="2999-01-01"))[0] == 0
    assert (await store.llm_usage_totals(scope_id=1, end="2000-01-01"))[0] == 0
    with pytest.raises(ValueError):
        await store.llm_usage_summary(scope_id=1, group_by="model; DROP TABLE llm_usage")


async def test_retention_and_privacy_delete(store):
    await _add(store, user=7)
    await _add(store, user=8)
    async with store.get_connection() as db:
        await db.execute("UPDATE llm_usage SET created_at = '2001-01-01T00:00:00' WHERE user_id = '8'")
        await db.commit()
    assert await store.purge_old_llm_usage(365) == 1
    assert await store.anonymize_llm_usage_user(7) == 1
    (row,) = await store.llm_usage_rows(scope_id=1)
    assert (row[2], row[3]) == ("0", "0") and row[11] == 30  # totals stay, the person is gone


# ── access, CSV, config ───────────────────────────────────────────────────

def test_who_may_view_costs():
    base = dict(is_bot_admin=False, is_discord_admin=False, user_id=5, role_ids=[20],
                viewer_user_ids=[], viewer_role_ids=[])
    assert CA.can_view_costs(**base) is False
    assert CA.can_view_costs(**{**base, "is_bot_admin": True})
    assert CA.can_view_costs(**{**base, "is_discord_admin": True})
    assert CA.can_view_costs(**{**base, "viewer_user_ids": [5]})
    assert CA.can_view_costs(**{**base, "viewer_role_ids": [20, 21]})
    assert CA.can_view_costs(**{**base, "viewer_role_ids": [21]}) is False


def test_csv_neutralises_formula_cells():
    data = CA.to_csv(["user", "cost"], [("=HYPERLINK(1)", 0.5), ("+1", None), ("@x", 1), ("-2", 2), ("ok", 3)])
    lines = data.decode().splitlines()
    assert lines[0] == "user,cost"
    assert lines[1].startswith("'=HYPERLINK(1)") and lines[2] == "'+1,"
    assert lines[3].startswith("'@x") and lines[4].startswith("'-2") and lines[5] == "ok,3"


def test_cost_and_token_text():
    assert CA.format_cost(None) == "unpriced"
    assert CA.format_cost(0.00123) == "$0.0012" and CA.format_cost(1234.5) == "$1,234.50"
    assert CA.format_cost(0) == "$0.00" and CA.format_tokens(1234567) == "1,234,567"


def test_config_block_and_its_defaults(caplog):
    assert _cost_audit_settings(None) == {}
    assert _cost_audit_settings({"enabled": False, "viewer_user_ids": ["5"], "viewer_role_ids": [6],
                                 "retention_days": 90}) == {
        "cost_audit_enabled": False, "cost_audit_viewer_user_ids": [5],
        "cost_audit_viewer_role_ids": [6], "cost_audit_retention_days": 90,
    }
    with caplog.at_level("ERROR"):
        assert _cost_audit_settings({"enabled": "yes", "viewer_user_ids": "abc", "retention_days": 0}) == {}
        assert _cost_audit_settings("on") == {}
        # A string or true/false is not a list of ids (council review).
        assert _cost_audit_settings({"viewer_user_ids": "123456789012345678"}) == {}
        assert _cost_audit_settings({"viewer_role_ids": [True]}) == {}
        assert _cost_audit_settings({"viewer_user_ids": {"111": "5"}}) == {}
    assert len(caplog.records) == 7


def test_viewers_can_be_listed_per_server():
    parsed = _cost_audit_settings({"viewer_user_ids": {"111": [5, "6"], 222: [7]}})
    assert parsed == {"cost_audit_viewer_user_ids_by_server": {111: [5, 6], 222: [7]}}
    by_server = parsed["cost_audit_viewer_user_ids_by_server"]
    assert CA.viewer_ids_for(111, [], by_server) == [5, 6]
    assert CA.viewer_ids_for(333, [9], by_server) == [9]  # a plain list reaches every server


def test_period_reads_dates_and_refuses_what_it_cannot_read():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    assert CA.parse_period(None, None, 7, now) == ("2026-12-11T12:00:00.000000Z", None, "last 7 days")
    start, end, label = CA.parse_period("2026-12-01", "2026-12-01", 30, now)
    assert (start, end) == ("2026-12-01T00:00:00.000000Z", "2026-12-02T00:00:00.000000Z")
    # An offset is turned into UTC, the form the rows are stored in.
    assert CA.parse_period("2026-12-01T05:00:00+05:00", None, 30, now)[0] == "2026-12-01T00:00:00.000000Z"
    # Fixed width: a whole-second row never sorts after a fractional bound.
    assert CA.stamp(datetime(2026, 12, 1)) < CA.parse_period("2026-12-01T02:00:00.5+02:00", None, 30, now)[0]
    with pytest.raises(CA.PeriodError):
        CA.parse_period(None, "9999-12-31", 30, now)
    # The label comes from the parsed dates, not the typed text.
    assert label == "2026-12-01 to 2026-12-01"
    assert CA.parse_period("2026-12-01T05:00:00+05:00", None, 30, now)[2] == (
        "2026-12-01 00:00 UTC to now")
    for bad in (("2026-13-01", "2026-12-31"), ("2026-12-01", "soon"), ("2026-12-10", "2026-12-01")):
        with pytest.raises(CA.PeriodError):
            CA.parse_period(*bad, 30, now)
    assert CA.safe_label("gpt`x") == "gpt'x"


def test_period_refuses_a_date_before_the_calendar_in_utc_and_pads_years():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    with pytest.raises(CA.PeriodError):
        CA.parse_period("0001-01-01T00:00+14:00", None, 30, now)
    # Years below 1000 keep four digits, so text order stays time order.
    assert CA.stamp(datetime(999, 1, 1)) == "0999-01-01T00:00:00.000000Z"
    assert CA.stamp(datetime(999, 1, 1)) < CA.stamp(datetime(2026, 1, 1))


def test_config_refuses_a_role_mapping_and_falsy_per_server_lists(caplog):
    with caplog.at_level("ERROR"):
        assert _cost_audit_settings({"viewer_role_ids": {"111": [5]}}) == {}
        assert _cost_audit_settings({"viewer_user_ids": {"111": 0}}) == {}
        assert _cost_audit_settings({"viewer_user_ids": {"111": ""}}) == {}
    assert len(caplog.records) == 3
    # A server listed with nothing (YAML null) still means no viewers there.
    assert _cost_audit_settings({"viewer_user_ids": {"111": None}}) == {
        "cost_audit_viewer_user_ids_by_server": {111: []}}


async def test_a_shared_worker_started_from_a_turn_is_not_billed_to_it():
    async def worker():
        CA.set_background_scope()
        return CA.current_scope()

    CA.set_usage_scope(scope_id=42, channel_id=5, user_id=7, feature="command")
    assert await asyncio.create_task(worker()) == CA.UsageScope()
    assert CA.current_scope().scope_id == 42  # the turn itself keeps its scope


async def test_the_embedding_worker_runs_unattributed(monkeypatch):
    from app.embedding_service import EmbeddingService

    seen = []
    original = CA.set_background_scope

    def recording():
        token = original()
        seen.append(CA.current_scope())
        return token

    monkeypatch.setattr(CA, "set_background_scope", recording)
    svc = object.__new__(EmbeddingService)
    svc._worker_task = None
    svc._queue = asyncio.Queue()
    CA.set_usage_scope(scope_id=42, channel_id=5, user_id=7, feature="command")
    await svc.start_worker()
    for _ in range(50):
        if seen:
            break
        await asyncio.sleep(0.01)
    svc._worker_task.cancel()
    await asyncio.gather(svc._worker_task, return_exceptions=True)
    assert seen == [CA.UsageScope()]


async def test_bot_close_waits_for_a_usage_write_before_closing_storage(monkeypatch):
    from unittest.mock import AsyncMock
    from app.discord_client import BBSBot

    order, gate, entered = [], asyncio.Event(), asyncio.Event()

    class Store:
        async def record_llm_usage(self, **kwargs):
            entered.set()
            await gate.wait()
            order.append("usage written")

        async def close_all_connections(self):
            order.append("storage closed")

    store = Store()
    assert CA.install(store)
    usage = {"usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
    write = asyncio.create_task(CA._installed.async_log_success_event({"model": "m"}, usage, None, None))
    await entered.wait()

    bot = BBSBot.__new__(BBSBot)
    bot._embedding_service = None
    bot._repo_visibility_heal_task = None
    bot.storage = store
    parent = next(c for c in BBSBot.__mro__[1:] if "close" in c.__dict__)
    monkeypatch.setattr(parent, "close", AsyncMock())
    closing = asyncio.create_task(BBSBot.close(bot))
    await asyncio.sleep(0.01)
    gate.set()
    await asyncio.gather(write, closing)
    assert order == ["usage written", "storage closed"]



async def test_a_connection_checked_out_before_close_is_not_pooled_after(tmp_path):
    """A usage write that outlives shutdown's wait must not refill the pool
    of a closed storage (CodeRabbit on PR 81)."""
    store = Storage(str(tmp_path / "late.sqlite3"))
    await store.init()
    async with store.get_connection() as conn:
        await store.close_all_connections()
        await conn.execute("SELECT 1")
    assert store._pool == []
    assert store._active_connections == 0  # the stale return is not counted
    async with store.get_connection():
        assert store._active_connections == 1
    assert len(store._pool) == 1  # a later checkout pools as usual
    assert store._active_connections == 0
    await store.close_all_connections()



def test_non_finite_viewer_ids_are_refused_not_fatal(caplog):
    with caplog.at_level("ERROR"):
        assert _cost_audit_settings({"viewer_user_ids": [float("inf")]}) == {}
        assert _cost_audit_settings({"viewer_role_ids": [float("inf")]}) == {}
        assert _cost_audit_settings({"viewer_user_ids": {"111": [float("inf")]}}) == {}
    assert len(caplog.records) == 3


def test_moving_a_reply_into_a_thread_keeps_the_deletion_epoch():
    with CA.usage_scope(scope_id=1, channel_id=2, user_id=3):
        CA.forget_user(3)
        before = CA.current_scope()
        CA.set_usage_channel(99)
        assert CA.current_scope() == CA.UsageScope(1, 99, 3, "chat", before.epoch)


async def test_a_return_waiting_on_the_pool_lock_while_storage_closes_is_not_pooled(tmp_path):
    """The race CodeRabbit described: the return waits for ``_pool_lock``
    while a close advances the generation under it."""
    store = Storage(str(tmp_path / "race.sqlite3"))
    await store.init()
    await store.close_all_connections()
    checked_out, release = asyncio.Event(), asyncio.Event()
    holder = {}

    async def use():
        async with store.get_connection() as conn:
            holder["conn"] = conn
            checked_out.set()
            await release.wait()

    task = asyncio.create_task(use())
    await checked_out.wait()
    await store._pool_lock.acquire()
    release.set()
    await asyncio.sleep(0.05)  # the return now waits for the lock
    assert not task.done()
    # What close_all_connections does under the lock.
    store._pool.clear()
    store._active_connections = 0
    store._pool_generation += 1
    store._pool_lock.release()
    await task
    assert holder["conn"] not in store._pool
    assert store._active_connections == 0
    async with store.get_connection():  # a new-generation checkout still pools
        assert store._active_connections == 1
    assert len(store._pool) == 1 and store._active_connections == 0
    await store.close_all_connections()
