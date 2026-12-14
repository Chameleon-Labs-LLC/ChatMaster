"""Contest lookup from user input (issue 24): title, ID, or autocomplete label."""
import pytest

from app.storage import Storage

LABEL_TITLE = "First to use all / commands"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "contest.sqlite3")
    monkeypatch.setenv("DB_PATH", db_path)
    storage = Storage(db_path)
    try:
        await storage.init()
        ids = {}
        for guild_id, title in ((1, "Warm up"), (1, LABEL_TITLE), (2, "Other guild")):
            async with storage.get_connection() as conn:
                cur = await conn.execute(
                    "INSERT INTO contest_events (guild_id, title, description, start_date, is_active, created_by, created_at) "
                    "VALUES (?, ?, 'd', '2026-12-01', 1, '9', '2026-12-01T00:00:00')",
                    (str(guild_id), title),
                )
                await conn.commit()
                ids[title] = cur.lastrowid
        storage.test_ids = ids
        yield storage
    finally:
        await storage.close_all_connections()


async def test_resolves_the_autocomplete_label(db):
    cid = db.test_ids[LABEL_TITLE]
    found = await db.resolve_contest(1, f"{LABEL_TITLE} (#{cid})")
    assert found and found[0] == cid and found[2] == LABEL_TITLE


@pytest.mark.parametrize("form", ["{title}", "{title_lower}", "{cid}", "#{cid}", "  {cid}  ", "Renamed since (#{cid})"])
async def test_resolves_title_and_id_forms(db, form):
    cid = db.test_ids[LABEL_TITLE]
    ref = form.format(title=LABEL_TITLE, title_lower=LABEL_TITLE.lower(), cid=cid)
    found = await db.resolve_contest(1, ref)
    assert found and found[0] == cid


async def test_label_with_a_stale_id_falls_back_to_the_title(db):
    found = await db.resolve_contest(1, "Warm up (#9999)")
    assert found and found[0] == db.test_ids["Warm up"]


async def test_never_returns_another_guilds_contest(db):
    other = db.test_ids["Other guild"]
    assert await db.resolve_contest(1, str(other)) is None
    assert await db.resolve_contest(1, f"#{other}") is None
    assert await db.resolve_contest(1, f"Other guild (#{other})") is None
    assert await db.resolve_contest(1, "Other guild") is None
    assert (await db.resolve_contest(2, str(other)))[0] == other


@pytest.mark.parametrize("ref", ["", "   ", "no such contest", "#", "(#)", "12abc"])
async def test_unknown_input_returns_none(db, ref):
    assert await db.resolve_contest(1, ref) is None


async def _add(db, guild_id, title):
    async with db.get_connection() as conn:
        cur = await conn.execute(
            "INSERT INTO contest_events (guild_id, title, description, start_date, is_active, created_by, created_at) "
            "VALUES (?, ?, 'd', '2026-12-01', 1, '9', '2026-12-02T00:00:00')",
            (str(guild_id), title),
        )
        await conn.commit()
        return cur.lastrowid


async def test_a_literal_title_wins_over_a_label_reading(db):
    # Contest A is "First…", contest B is literally titled "First… (#A)".
    cid = db.test_ids[LABEL_TITLE]
    label = f"{LABEL_TITLE} (#{cid})"
    literal = await _add(db, 1, label)
    assert (await db.resolve_contest(1, label))[0] == literal
    # The autocomplete value names each contest by ID, whatever its title.
    assert (await db.resolve_contest(1, f"#{cid}"))[0] == cid
    assert (await db.resolve_contest(1, f"#{literal}"))[0] == literal


async def test_hash_id_is_an_id_before_it_is_a_title(db):
    cid = db.test_ids["Warm up"]
    titled = await _add(db, 1, f"#{cid}")
    assert (await db.resolve_contest(1, f"#{cid}"))[0] == cid
    assert (await db.resolve_contest(1, f"#{titled}"))[0] == titled
    # With no such ID in this guild, "#N" can still be a title.
    odd = await _add(db, 1, "#99999")
    assert (await db.resolve_contest(1, "#99999"))[0] == odd


@pytest.mark.parametrize("number", ["9223372036854775808", "9" * 40])
async def test_out_of_range_ids_are_unmatched_and_titles_still_work(db, number):
    assert await db.resolve_contest(1, number) is None
    assert await db.resolve_contest(1, f"#{number}") is None
    assert await db.resolve_contest(1, number, prefer_id=True) is None
    assert await db.resolve_contest(1, f"Nothing (#{number})") is None
    literal = await _add(db, 1, f"Finals (#{number})")
    assert (await db.resolve_contest(1, f"Finals (#{number})"))[0] == literal
    # A label with an unusable ID falls back to its title part.
    assert (await db.resolve_contest(1, f"Warm up (#{number})"))[0] == db.test_ids["Warm up"]


async def test_exact_title_with_outer_spaces_wins_over_the_trimmed_one(db):
    padded = await _add(db, 1, " Warm up ")
    assert (await db.resolve_contest(1, " Warm up "))[0] == padded
    assert (await db.resolve_contest(1, "Warm up"))[0] == db.test_ids["Warm up"]


async def test_bare_number_is_a_title_first_unless_the_caller_prefers_ids(db):
    cid = db.test_ids["Warm up"]
    numeric = await _add(db, 1, str(cid))
    assert (await db.resolve_contest(1, str(cid)))[0] == numeric
    assert (await db.resolve_contest(1, str(cid), prefer_id=True))[0] == cid
    # prefer_id never crosses guilds either.
    other = db.test_ids["Other guild"]
    assert await db.resolve_contest(1, str(other), prefer_id=True) is None


async def test_the_largest_sqlite_id_is_still_an_id(db):
    biggest = 2**63 - 1
    async with db.get_connection() as conn:
        await conn.execute(
            "INSERT INTO contest_events (id, guild_id, title, description, start_date, is_active, created_by, created_at) "
            "VALUES (?, '1', 'Huge', 'd', '2026-12-01', 1, '9', '2026-12-03T00:00:00')",
            (biggest,),
        )
        await conn.commit()
    assert (await db.resolve_contest(1, f"#{biggest}"))[0] == biggest
    assert (await db.resolve_contest(1, str(biggest), prefer_id=True))[0] == biggest


def test_choice_label_keeps_the_id_when_the_title_is_long():
    from app.discord_client import contest_choice_label

    assert contest_choice_label(2, "Warm up") == "Warm up (#2)"
    long_title = "x" * 150
    first, second = contest_choice_label(7, long_title), contest_choice_label(12345, long_title)
    assert len(first) <= 100 and len(second) <= 100
    assert first.endswith(" (#7)") and second.endswith(" (#12345)")
    assert first != second
    # Exactly at the limit, nothing is cut.
    exact = "y" * (100 - len(" (#7)"))
    assert contest_choice_label(7, exact) == f"{exact} (#7)"
