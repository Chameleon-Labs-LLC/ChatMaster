"""PETSCII tiles (private tracker issue 163)."""
import re
import struct
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import petscii as P


def _emoji(name, id_, animated=False):
    return SimpleNamespace(name=name, id=id_, animated=animated)


# ── Catalogue ─────────────────────────────────────────────────────────────

def test_catalogue_integrity():
    for name, t in P.CATALOGUE.items():
        assert name == t.name
        assert re.fullmatch(r"petscii_[0-9a-f]{2}s?", name)
        assert 2 <= len(name) <= 32
        assert len(t.bitmap) == 8 and all(len(r) == 8 and set(r) <= {"#", "."} for r in t.bitmap)
        assert t.description
    unshifted = [t for t in P.CATALOGUE.values() if not t.shifted]
    shifted = sorted(t.key for t in P.CATALOGUE.values() if t.shifted)
    assert len(unshifted) == 64
    assert shifted == ["7es", "7fs", "a9s", "bas"]
    assert len(P.CATALOGUE) == 68


def test_bitmaps_are_distinct():
    seen = {}
    for t in P.CATALOGUE.values():
        assert t.bitmap not in seen, f"{t.name} draws the same as {seen.get(t.bitmap)}"
        seen[t.bitmap] = t.name


# ── Parsing ───────────────────────────────────────────────────────────────

def _names(res):
    return [t.name for t in res.tiles]


@pytest.mark.parametrize("spec", ["a0", "0xA0", "$a0", "A0", "0XA0"])
def test_parse_single_forms(spec):
    assert _names(P.parse_codes(spec)) == ["petscii_a0"]


@pytest.mark.parametrize("spec", ["a0-a3", "0xa0-0xa3", "$A0-$A3", "a3-a0"])
def test_parse_ranges(spec):
    assert _names(P.parse_codes(spec)) == ["petscii_a0", "petscii_a1", "petscii_a2", "petscii_a3"]


def test_parse_shifted_suffix_and_all():
    assert _names(P.parse_codes("a9s")) == ["petscii_a9s"]
    assert len(P.parse_codes("all").tiles) == 64
    assert len(P.parse_codes("all", mode="both").tiles) == 68


def test_parse_aliases_and_skips():
    res = P.parse_codes("e1, a1 41 zz a1")
    assert _names(res) == ["petscii_a1"]
    assert ("e1", "same tile as a1") in res.skipped
    assert ("41", "not a graphic character") in res.skipped
    assert ("zz", "not a hex code") in res.skipped
    assert _names(P.parse_codes("ff")) == ["petscii_7e"]
    assert _names(P.parse_codes("c0")) == ["petscii_60"]


def test_parse_both_modes():
    assert _names(P.parse_codes("a9", mode="both")) == ["petscii_a9", "petscii_a9s"]
    # a1 looks the same in both sets: one tile, no error
    res = P.parse_codes("a1", mode="both")
    assert _names(res) == ["petscii_a1"] and not res.skipped
    # shifted-mode letters are not graphics
    assert P.parse_codes("61", mode="shifted").skipped == [("61", "not a graphic character")]


def test_parse_junk_never_raises():
    for spec in ["", "   ", ",,,", "0x", "$", "a0-", "-a0", "00-ff", "g1", "a0s-a3", "1" * 500]:
        P.parse_codes(spec)
    assert P.parse_codes("").skipped == [("", "no codes given")]
    big = P.parse_codes("00-ff")
    assert len(big.tiles) == 64


def test_parse_token_limit():
    res = P.parse_codes(" ".join(["a0"] * 100))
    assert _names(res) == ["petscii_a0"]
    assert any(why == "too many codes in one request" for _, why in res.skipped)


# ── PNG ───────────────────────────────────────────────────────────────────

def _decode(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", png[16:24])
    pos, idat = 8, b""
    while pos < len(png):
        length = struct.unpack(">I", png[pos:pos + 4])[0]
        kind = png[pos + 4:pos + 8]
        data = png[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", png[pos + 8 + length:pos + 12 + length])[0]
        assert crc == zlib.crc32(kind + data) & 0xFFFFFFFF
        if kind == b"IDAT":
            idat += data
        pos += 12 + length
    return w, h, zlib.decompress(idat)


def test_png_valid():
    png = P.tile_png(P.CATALOGUE["petscii_7b"])
    w, h, raw = _decode(png)
    assert (w, h) == (128, 128)
    assert len(png) < 256 * 1024
    assert len(raw) == 128 * (1 + 128 * 3)
    pixels = set()
    for y in range(128):
        row = raw[y * 385 + 1:(y + 1) * 385]
        pixels |= {row[i:i + 3] for i in range(0, len(row), 3)}
    assert pixels == {bytes(P.FG), bytes(P.BG)}


def test_contact_sheet_size():
    tiles = list(P.CATALOGUE.values())[:10]
    w, h, _ = _decode(P.contact_sheet_png(tiles, per_row=8))
    assert (w, h) == (512, 128)
    w, h, _ = _decode(P.contact_sheet_png(tiles[:3]))
    assert (w, h) == (192, 64)


# ── Prompt and replies ────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["draw a house in petscii", "commodore 64 graphics",
                                  "c64 art please", "Draw me a robot",
                                  "draw a picture of a cat", "make me a little drawing"])
def test_wants_petscii_true(text):
    assert P.wants_petscii(text)


@pytest.mark.parametrize("text", ["what's the weather", "it was a draw", "drawers", "",
                                  "how do I make pixel art in Aseprite?",
                                  "let's draw a conclusion", "draw a card", "drawing the line",
                                  "ascii art of a cat"])
def test_wants_petscii_false(text):
    assert not P.wants_petscii(text)


def test_prompt_lists_placeholders_not_ids():
    p = P.petscii_prompt()
    assert "{p:a0}" in p and "{p:a9s}" in p
    assert "<:" not in p
    assert "6 rows of 8 tiles" in p
    assert "code block" in p


def test_expand_prefers_guild_then_app():
    guild = {"petscii_a0": _emoji("petscii_a0", 1)}
    app = {"petscii_a0": _emoji("petscii_a0", 2), "petscii_a1": _emoji("petscii_a1", 3)}
    assert P.expand_placeholders("{p:a0}{p:A1}", guild, app) == "<:petscii_a0:1><:petscii_a1:3>"


def test_expand_drops_unknown_and_fake_ids():
    app = {"petscii_a0": _emoji("petscii_a0", 2)}
    assert P.expand_placeholders("{p:zz}x{p:a9s}", {}, {}) == "{p:zz}x"
    assert P.expand_placeholders("{p:a9s}x", {}, {}) == "x"
    assert P.expand_placeholders("a <:petscii_a0:999> b", {}, app) == "a  b"
    assert P.expand_placeholders("a <:petscii_a0:2> b", {}, app) == "a <:petscii_a0:2> b"
    assert P.expand_placeholders("hi <:party:42>", {}, app) == "hi <:party:42>"


def test_rows_capped():
    app = {"petscii_a0": _emoji("petscii_a0", 2)}
    out = P.expand_placeholders("{p:a0}" * 10 + "\n" + "{p:a0}" * 2, {}, app)
    first, second = out.split("\n")
    assert first.count("<:petscii_a0:2>") == 8
    assert second.count("<:petscii_a0:2>") == 2


def test_split_picture():
    row = "<:petscii_a0:123456789012345678>" * 8
    text = "\n".join([row] * 30)  # ~7.7k chars: 4 messages, cut to 3
    parts = P.split_picture(text, limit=2000, max_messages=3)
    assert len(parts) <= 3
    for part in parts:
        assert len(part) <= 2000
        for line in part.split("\n"):
            assert line == row or line == P.CUT_NOTE
    assert parts[-1].endswith(P.CUT_NOTE)
    short = P.split_picture("hello\n" + row)
    assert short == ["hello\n" + row]


# ── Application emoji sync ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sync_creates_only_missing():
    client = SimpleNamespace(
        fetch_application_emojis=AsyncMock(return_value=[_emoji("petscii_a0", 1), _emoji("other", 2)]),
        create_application_emoji=AsyncMock(side_effect=lambda name, image: _emoji(name, 100)),
    )
    owned = await P.sync_app_emoji(client, pause=0)
    assert set(owned) == set(P.CATALOGUE)
    created = [c.kwargs["name"] for c in client.create_application_emoji.call_args_list]
    assert "petscii_a0" not in created and len(created) == 67 == len(set(created))


@pytest.mark.asyncio
async def test_sync_failure_is_logged_not_raised(caplog):
    client = SimpleNamespace(fetch_application_emojis=AsyncMock(side_effect=RuntimeError("no")),
                             create_application_emoji=AsyncMock())
    assert await P.sync_app_emoji(client, pause=0) == {}
    assert any(r.levelname == "ERROR" for r in caplog.records)
    client.create_application_emoji.assert_not_called()


@pytest.mark.asyncio
async def test_sync_create_failure_continues():
    def create(name, image):
        if name == "petscii_a1":
            raise RuntimeError("rate limited")
        return _emoji(name, 5)

    client = SimpleNamespace(fetch_application_emojis=AsyncMock(return_value=[]),
                             create_application_emoji=AsyncMock(side_effect=create))
    owned = await P.sync_app_emoji(client, pause=0)
    assert "petscii_a1" not in owned and len(owned) == 67


# ── Install planning ──────────────────────────────────────────────────────

def test_plan_install_slots():
    spec = P.parse_codes("a0-ab")
    plan = P.plan_install(spec, set(), emoji_limit=50, static_in_use=19)
    assert len(plan.create) == 12 and plan.free_slots == 31
    assert "Creates 12 emoji. This server has 31 of 50 static slots free." in P.preview_text(plan)
    spec = P.parse_codes("all")
    plan = P.plan_install(spec, set(), emoji_limit=50, static_in_use=19)
    assert len(plan.create) == 31 and len(plan.over_limit) == 33
    text = P.preview_text(plan)
    assert "Creates 31 emoji" in text and "Not enough slots for 33 more" in text
    assert [t.code for t in plan.create] == sorted(t.code for t in plan.create)


def test_plan_install_skips_installed_and_full_server():
    spec = P.parse_codes("a0 a1")
    plan = P.plan_install(spec, {"petscii_a0"}, emoji_limit=50, static_in_use=10)
    assert [t.name for t in plan.create] == ["petscii_a1"]
    assert ("a0", "already installed") in plan.skipped
    full = P.plan_install(spec, set(), emoji_limit=50, static_in_use=50)
    assert full.create == [] and len(full.over_limit) == 2
    assert "Nothing to create." in P.preview_text(full)


# ── Installing into a server ──────────────────────────────────────────────

def _guild(*, can_create=True, emojis=(), limit=50, create=None):
    perms = SimpleNamespace(create_expressions=can_create, manage_expressions=False)
    return SimpleNamespace(
        id=1, emojis=list(emojis), emoji_limit=limit,
        me=SimpleNamespace(guild_permissions=perms),
        create_custom_emoji=AsyncMock(side_effect=create),
    )


@pytest.mark.asyncio
async def test_install_needs_permission():
    g = _guild(can_create=False)
    report = await P.install_into_guild(g, P.parse_codes("a0 a1").tiles, reason="r", pause=0)
    assert report == P.PERMISSION_HELP
    g.create_custom_emoji.assert_not_called()


@pytest.mark.asyncio
async def test_install_creates_with_reason_and_rechecks_slots():
    # 49 of 50 slots used now (the preview may have said more were free)
    used = [_emoji(f"e{i}", i) for i in range(49)]
    g = _guild(emojis=used + [_emoji("petscii_a0", 99)])
    g.emojis = used[:48] + [_emoji("petscii_a0", 99)]  # 49 static in use
    report = await P.install_into_guild(g, P.parse_codes("a0-a3").tiles, reason="PETSCII tiles requested by Pat", pause=0)
    names = [c.kwargs["name"] for c in g.create_custom_emoji.call_args_list]
    assert names == ["petscii_a1"]
    assert all(c.kwargs["reason"] == "PETSCII tiles requested by Pat" for c in g.create_custom_emoji.call_args_list)
    assert "Created 1 PETSCII emoji." in report
    assert "Already installed: 1." in report
    assert "no free slots" in report


@pytest.mark.asyncio
async def test_install_partial_failure_reported():
    def create(name, image, reason):
        if name == "petscii_a1":
            raise RuntimeError("boom")
        return _emoji(name, 7)

    g = _guild(create=create)
    report = await P.install_into_guild(g, P.parse_codes("a0-a2").tiles, reason="r", pause=0)
    assert g.create_custom_emoji.call_count == 3
    assert "Created 2 PETSCII emoji." in report and "Failed: `petscii_a1`" in report


def _http_error(cls, status, code):
    return cls(SimpleNamespace(status=status, reason="x"), {"code": code, "message": "x"})


@pytest.mark.asyncio
async def test_install_stops_when_permission_removed_midway():
    import discord

    def create(name, image, reason):
        raise _http_error(discord.Forbidden, 403, 50013)

    g = _guild(create=create)
    report = await P.install_into_guild(g, P.parse_codes("a0-a3").tiles, reason="r", pause=0)
    assert g.create_custom_emoji.call_count == 1
    assert "Stopped before: 3 more." in report


def test_never_touches_other_emoji():
    # The module has no code path that edits or deletes an emoji.
    import inspect
    src = inspect.getsource(P)
    # The one edit allowed is the preview message's own (on timeout).
    src = src.replace("self.message.edit(", "", 1)
    assert ".delete(" not in src and ".edit(" not in src


def test_list_text():
    g = _guild(emojis=[_emoji("petscii_a1", 1), _emoji("petscii_a0", 2), _emoji("party", 3)])
    text = P.list_text(g, 68)
    assert "This server has 2 of 68 PETSCII tiles" in text
    assert text.index("petscii_a0") < text.index("petscii_a1")
    assert "my own set of 68 tiles" in text
    assert "not loaded" in P.list_text(_guild(), 0)


# ── The preview's buttons ─────────────────────────────────────────────────

def _interaction(user_id, guild=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id, display_name="Pat"),
        guild=guild,
        channel=SimpleNamespace(send=AsyncMock()),
        response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
        edit_original_response=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_install_view_only_requester():
    view = P.InstallView(5, P.parse_codes("a0").tiles)
    other = _interaction(6, _guild())
    await view.install.callback(other)
    other.response.send_message.assert_awaited_once()
    assert other.guild.create_custom_emoji.call_count == 0
    await view.cancel.callback(other)
    assert other.response.edit_message.await_count == 0


@pytest.mark.asyncio
async def test_install_view_installs_and_reports():
    g = _guild(create=lambda name, image, reason: _emoji(name, 1))
    view = P.InstallView(5, P.parse_codes("a0 a1").tiles)
    view.pause = 0
    it = _interaction(5, g)
    await view.install.callback(it)
    assert g.create_custom_emoji.call_count == 2
    assert "requested by Pat" in g.create_custom_emoji.call_args.kwargs["reason"]
    report = it.edit_original_response.call_args.kwargs["content"]
    assert "Created 2 PETSCII emoji." in report


@pytest.mark.asyncio
async def test_install_view_falls_back_to_channel_after_token_expiry():
    g = _guild(create=lambda name, image, reason: _emoji(name, 1))
    view = P.InstallView(5, P.parse_codes("a0").tiles)
    view.pause = 0
    it = _interaction(5, g)
    it.edit_original_response = AsyncMock(side_effect=RuntimeError("Unknown Webhook"))
    await view.install.callback(it)
    it.channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_creates_nothing():
    g = _guild()
    view = P.InstallView(5, P.parse_codes("a0").tiles)
    it = _interaction(5, g)
    await view.cancel.callback(it)
    g.create_custom_emoji.assert_not_called()
    assert "Nothing was created" in it.response.edit_message.call_args.kwargs["content"]


# ── Council review follow-ups ─────────────────────────────────────────────

def test_ordinary_text_and_code_untouched():
    app = {"petscii_a0": _emoji("petscii_a0", 2)}
    for text in ["f'{p:.2f}'", "{p:1}", "use {p} here", "`{p:a0}`", "```\n{p:a0}\n<:petscii_a0:999>\n```"]:
        assert P.expand_placeholders(text, {}, app) == text
    assert P.expand_placeholders("`{p:a0}` and {p:a0}", {}, app) == "`{p:a0}` and <:petscii_a0:2>"


def test_usable_tiles_skip_restricted_and_unavailable():
    ok = SimpleNamespace(name="petscii_a0", id=1, animated=False, available=True, roles=[])
    locked = SimpleNamespace(name="petscii_a1", id=2, animated=False, available=True, roles=[object()])
    gone = SimpleNamespace(name="petscii_a2", id=3, animated=False, available=False, roles=[])
    assert set(P.usable_tiles([ok, locked, gone])) == {"petscii_a0"}
    app = {"petscii_a1": _emoji("petscii_a1", 9)}
    usable = P.usable_tiles([ok, locked, gone])
    assert P.expand_placeholders("{p:a1}", usable, app) == "<:petscii_a1:9>"


def test_prompt_lists_only_available_tiles():
    p = P.petscii_prompt({"petscii_a0", "petscii_7b"})
    assert "{p:a0}" in p and "{p:7b}" in p and "{p:a1}" not in p


@pytest.mark.asyncio
async def test_install_view_rechecks_authorization():
    g = _guild()
    view = P.InstallView(5, P.parse_codes("a0").tiles, authorize=lambda it: False)
    it = _interaction(5, g)
    await view.install.callback(it)
    g.create_custom_emoji.assert_not_called()
    assert "no longer have permission" in it.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_concurrent_installs_do_not_duplicate():
    import asyncio
    live = []

    async def create(name, image, reason):
        await asyncio.sleep(0)
        e = _emoji(name, len(live) + 1)
        live.append(e)
        return e

    g = _guild(create=create)
    g.id = 777
    g.fetch_emojis = AsyncMock(side_effect=lambda: list(live))
    tiles = P.parse_codes("a0-a2").tiles
    await asyncio.gather(P.install_into_guild(g, tiles, reason="r", pause=0),
                         P.install_into_guild(g, tiles, reason="r", pause=0))
    names = [c.kwargs["name"] for c in g.create_custom_emoji.call_args_list]
    assert sorted(names) == ["petscii_a0", "petscii_a1", "petscii_a2"]


# ── Review fixes (cl-pr-reviewer on PR 68) ────────────────────────────────

_REAL_ID = 1234567890123456789  # Discord snowflakes are 19 digits now


def test_full_size_picture_fits_one_message():
    app = {"petscii_a0": _emoji("petscii_a0", _REAL_ID)}
    rows = "\n".join(["{p:a0}" * P.MAX_ROW_TILES] * P.MAX_PICTURE_ROWS)
    out = P.expand_placeholders(rows, {}, app)
    with_prefix = "🎭 _(Some Personality Name)_\n" + out
    assert len(with_prefix) <= 2000
    assert P.split_picture(with_prefix) == [with_prefix]


def test_prompt_states_the_small_picture_size_and_the_screen_default():
    p = P.petscii_prompt()
    assert f"up to {P.MAX_PICTURE_ROWS} rows of {P.MAX_ROW_TILES} tiles" in p
    assert "40 tiles wide and 25 rows" in p
    assert "e light blue" in p and "0 black" in p and "{bg:N}" in p


def test_long_text_with_a_small_picture_is_sent_in_full():
    row = f"<:petscii_a0:{_REAL_ID}>" * 4
    prose = [f"Paragraph {i}: " + "words " * 60 for i in range(40)]  # ~15k chars
    text = "\n".join(prose[:20] + [row, row] + prose[20:])
    parts = P.split_picture(text, limit=1900)
    assert len(parts) > 3
    assert P.CUT_NOTE not in "\n".join(parts)
    assert "\n".join(parts) == text
    assert all(len(p) <= 1900 for p in parts)


def test_overlong_line_never_cut_inside_a_tile():
    token = f"<:petscii_a0:{_REAL_ID}>"
    line = "x" * 1985 + token + " tail"
    parts = P.split_picture(line, limit=2000)
    assert parts[0] == "x" * 1985
    assert parts[1].startswith(token)


@pytest.mark.asyncio
async def test_preview_timeout_disables_buttons():
    view = P.InstallView(5, P.parse_codes("a0").tiles)
    await view.on_timeout()  # no message yet: nothing to edit, no error
    view.message = SimpleNamespace(edit=AsyncMock())
    await view.on_timeout()
    assert all(child.disabled for child in view.children)
    kwargs = view.message.edit.call_args.kwargs
    assert "expired" in kwargs["content"] and kwargs["view"] is None


@pytest.mark.asyncio
async def test_report_fallback_failure_is_logged(caplog):
    g = _guild(create=lambda name, image, reason: _emoji(name, 1))
    view = P.InstallView(5, P.parse_codes("a0").tiles)
    view.pause = 0
    it = _interaction(5, g)
    it.edit_original_response = AsyncMock(side_effect=RuntimeError("Unknown Webhook"))
    it.channel.send = AsyncMock(side_effect=RuntimeError("Missing Access"))
    await view.install.callback(it)
    assert "install report could not be delivered" in caplog.text
    assert "Created 1 PETSCII emoji." in caplog.text


# ── Post-merge review (PR 68) ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_install_stops_when_the_server_fills_up():
    import discord

    def create(name, image, reason):
        raise _http_error(discord.HTTPException, 400, P.MAX_EMOJI_REACHED)

    g = _guild(create=create)
    report = await P.install_into_guild(g, P.parse_codes("a0-a3").tiles, reason="r", pause=0)
    assert g.create_custom_emoji.call_count == 1
    assert "Stopped before: 3 more." in report


@pytest.mark.asyncio
async def test_other_errors_do_not_stop_the_install():
    import discord

    def create(name, image, reason):
        raise _http_error(discord.HTTPException, 400, 50035)  # invalid form body

    g = _guild(create=create)
    await P.install_into_guild(g, P.parse_codes("a0-a2").tiles, reason="r", pause=0)
    assert g.create_custom_emoji.call_count == 3


def test_compact_tiles_round_trips_placeholders():
    app = {"petscii_a0": _emoji("petscii_a0", 1234567890123456789),
           "petscii_7es": _emoji("petscii_7es", 2234567890123456789)}
    text = "A house:\n{p:a0}{p:7es}\n`<:petscii_a0:1>` stays"
    shown = P.expand_placeholders(text, {}, app)
    assert "<:petscii_a0:1234567890123456789>" in shown
    assert P.compact_tiles(shown) == "A house:\n{p:a0}{p:7es}\n`<:petscii_a0:1>` stays"
    assert P.compact_tiles("no tiles here") == "no tiles here"
    assert P.compact_tiles("<:PETSCII_A0:5>") == "{p:a0}"


def test_has_tile_token_sees_static_and_animated_tiles():
    assert P.has_tile_token("x <:petscii_a0:1> y")
    assert P.has_tile_token("<a:petscii_7es:2>")
    assert not P.has_tile_token("<:other:3> {p:a0}")
    assert not P.has_tile_token("")


# ── Screens: any size, in colour, as one image (ops issue 165) ────────────

def _png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def _png_pixels(data):
    """Decode the PNG written by ``_png`` (8-bit RGB, filter 0 on every row)."""
    width, height = _png_size(data)
    start = data.index(b"IDAT") + 4
    length = struct.unpack(">I", data[start - 8:start - 4])[0]
    raw = zlib.decompress(data[start:start + length])
    stride = 1 + width * 3
    return [raw[y * stride + 1:(y + 1) * stride] for y in range(height)]


def _row(n, colour=""):
    return ("{p:a0" + colour + "}") * n


def test_small_plain_picture_is_not_a_screen():
    text = "Here:\n" + "\n".join([_row(P.MAX_ROW_TILES)] * P.MAX_PICTURE_ROWS)
    assert P.extract_screens(text) == (text, [])


def test_c64_size_picture_becomes_a_screen_with_a_caption():
    text = "Look:\n" + "\n".join([_row(40)] * 25) + "\nDone."
    out, screens = P.extract_screens(text)
    assert out == "Look:\n🖼️ PETSCII picture, 40x25 (tiles below)\nDone."
    (screen,) = screens
    assert screen.emoji  # plain: posted as tiles, not an image (ops #173)
    assert (screen.cols, len(screen.rows)) == (P.SCREEN_COLS, P.SCREEN_ROWS)
    assert screen.background == P.DEFAULT_BG
    assert set(c for row in screen.rows for _, c in row) == {P.DEFAULT_FG}


@pytest.mark.parametrize("text", [
    "{p:a9:7}{p:a0}",              # colour on one tile
    "{bg:0}\n{p:a9}{p:a0}",        # background line
    _row(P.MAX_ROW_TILES + 1),     # too wide for inline
])
def test_colour_or_size_makes_a_small_picture_a_screen(text):
    out, screens = P.extract_screens(text)
    assert len(screens) == 1 and "{p:" not in out and "{bg:" not in out


def test_any_size_is_taken_whole():
    out, (screen,) = P.extract_screens("\n".join([_row(160)] * 100))
    assert screen.size_text == "160x100"
    assert _png_size(P.screen_png(screen)) == (160 * 8, 100 * 8)


def test_screen_in_a_code_block_is_left_alone():
    text = "```\n" + "\n".join([_row(40)] * 25) + "\n```"
    assert P.extract_screens(text) == (text, [])


def test_bg_line_without_a_picture_stays_as_text():
    text = "{bg:2}\nno picture here"
    assert P.extract_screens(text) == (text, [])


def test_two_screens_and_the_cap():
    block = "\n".join([_row(9)] * 2)
    out, screens = P.extract_screens(f"{block}\nand\n{block}")
    assert len(screens) == 2 and out.count("PETSCII picture, 9x2") == 2
    many = "\nx\n".join([block] * (P.MAX_SCREENS_PER_REPLY + 1))
    out, screens = P.extract_screens(many)
    assert len(screens) == P.MAX_SCREENS_PER_REPLY and out.count("{p:a0}") == 18


def test_screen_png_draws_colours_background_and_padding():
    # A tile whose top row is fully lit, in white, then a blank tile.
    lit = next(t for t in P.CATALOGUE.values() if all(set(r) == {"#"} for r in t.bitmap[:1]))
    text = "{bg:0}\n{p:" + lit.key + ":1}{p:a0}\n{p:a0:2}"
    _, (screen,) = P.extract_screens(text)
    data = P.screen_png(screen, 1)
    assert _png_size(data) == (16, 16)
    rows = _png_pixels(data)
    white, black = bytes(P.C64_COLOURS[1][1]), bytes(P.C64_COLOURS[0][1])
    assert rows[0][:3] == white          # top-left dot of the lit tile, in its colour
    assert rows[0][8 * 3:9 * 3] == black  # the blank tile shows the background
    assert rows[8] == black * 16          # short second row is padded with background


def test_unknown_tile_is_drawn_as_background():
    screen = P.Screen(rows=((("ff", 1),),), background=2)
    assert set(_png_pixels(P.screen_png(screen, 1))) == {bytes(P.C64_COLOURS[2][1]) * 8}


def test_screen_scale_and_limits():
    c64 = P.Screen(rows=tuple(tuple(("a0", 14) for _ in range(40)) for _ in range(25)))
    assert P.screen_scale(c64) == 4 and _png_size(P.screen_file_bytes(c64)) == (1280, 800)
    wide = P.Screen(rows=(tuple(("a0", 14) for _ in range(512)),))
    assert P.screen_scale(wide) == 1
    too_wide = P.Screen(rows=(tuple(("a0", 14) for _ in range(513)),))
    assert P.screen_scale(too_wide) == 0
    with pytest.raises(ValueError):
        P.screen_file_bytes(too_wide)


def test_oversized_file_is_scaled_down(monkeypatch):
    screen = P.Screen(rows=tuple(tuple(("7f", 14) for _ in range(40)) for _ in range(25)))
    full = len(P.screen_png(screen, 4))
    monkeypatch.setattr(P, "MAX_SCREEN_BYTES", full - 1)
    assert _png_size(P.screen_file_bytes(screen)) == (640, 400)
    monkeypatch.setattr(P, "MAX_SCREEN_BYTES", 10)
    with pytest.raises(ValueError):
        P.screen_file_bytes(screen)


def test_inline_expansion_ignores_a_colour_digit():
    app = {"petscii_a0": _emoji("petscii_a0", _REAL_ID)}
    assert P.expand_placeholders("{p:a0:7}", {}, app) == f"<:petscii_a0:{_REAL_ID}>"


async def test_send_screens_posts_one_png_each_and_a_notice_when_too_large():
    import discord
    from app.discord_client import BBSBot

    channel = SimpleNamespace(id=1, send=AsyncMock())
    message = SimpleNamespace(channel=channel)
    ok = P.Screen(rows=((("a0", 1),) * 9,))
    too_big = P.Screen(rows=(tuple(("a0", 14) for _ in range(513)),))
    await BBSBot._send_petscii_screens(SimpleNamespace(), message, [ok, too_big])

    first, second = channel.send.await_args_list
    sent = first.kwargs["file"]
    assert isinstance(sent, discord.File) and sent.filename == "petscii_9x1_1.png"
    assert sent.fp.read()[:4] == b"\x89PNG"
    assert "too large" in second.args[0] and "513x1" in second.args[0]


async def test_send_screens_stops_quietly_without_permission():
    import discord
    from app.discord_client import BBSBot

    forbidden = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no")
    channel = SimpleNamespace(id=1, send=AsyncMock(side_effect=forbidden))
    screen = P.Screen(rows=((("a0", 1),) * 9,))
    await BBSBot._send_petscii_screens(SimpleNamespace(), SimpleNamespace(channel=channel), [screen, screen])
    assert channel.send.await_count == 1

    # With the session, the lost permission is recorded like any other send (#120).
    noted = []
    bot = SimpleNamespace(_note_lost_send_permission=lambda m, s, e: noted.append((s, e)))
    await BBSBot._send_petscii_screens(bot, SimpleNamespace(channel=channel), [screen], "session")
    assert noted == [("session", forbidden)]


# ── Council findings on the screens PR ────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Use `tile` {p:a9:7}",                       # inline code before a tile
    "{p:a9:7} `yellow triangle`",                # inline code after a tile
    "``{p:a9:7}``",                              # double backticks
    "Tile {p:a9:7} is yellow",                   # words around a tile
    "```\n" + "{p:a0}" * 9,                      # a fence left unclosed
    "~~~\n{bg:0}\n{p:a9:7}\n~~~",                # a tilde fence
    "{bg:2}\nno picture here, but {p:a0} later",  # bg line with no picture after it
    "{p:a0:16}",                                 # past the 16 colours
    "see ```x``` here\n```\n" + "{p:a0}" * 9,     # one-line span, then an unclosed fence
    "{p:a0:g}",                                  # not a hex colour
])
def test_extract_leaves_everything_that_is_not_a_whole_line_picture(text):
    assert P.extract_screens(text) == (text, [])


def test_seven_rows_of_one_tile_is_a_screen_and_uppercase_is_read():
    out, (screen,) = P.extract_screens("\n".join(["{P:A0}"] * (P.MAX_PICTURE_ROWS + 1)))
    assert screen.size_text == "1x7" and out == P.screen_caption(screen)
    _, (coloured,) = P.extract_screens("{BG:F}\n{P:A9:E}")
    assert coloured.background == 15 and coloured.rows == ((("a9", 14),),)


def test_small_inline_picture_and_a_screen_in_one_reply():
    small = "{p:a0}{p:a9}"
    text = f"small:\n{small}\n\nbig:\n" + "\n".join(["{p:a0}" * 40] * 25)
    out, screens = P.extract_screens(text)
    assert len(screens) == 1 and small in out and out.count("PETSCII picture") == 1


def test_blank_line_splits_a_picture_in_two():
    block = "\n".join(["{p:a0}" * 9] * 2)
    _, screens = P.extract_screens(f"{block}\n\n{block}")
    assert [s.size_text for s in screens] == ["9x2", "9x2"]


def test_empty_screen_and_explicit_scale_past_the_bound_are_refused():
    empty = P.Screen(rows=((),))
    assert P.screen_scale(empty) == 0
    with pytest.raises(ValueError):
        P.screen_png(empty)
    wide = P.Screen(rows=(tuple(("a0", 14) for _ in range(512)),))
    assert _png_size(P.screen_png(wide)) == (4096, 8)
    with pytest.raises(ValueError):
        P.screen_png(wide, 2)
    with pytest.raises(ValueError):
        P.screen_png(P.Screen(rows=(tuple(("a0", 14) for _ in range(513)),)), 1)


def test_prompt_draws_only_on_request():
    p = P.petscii_prompt()
    assert "Draw only when the user asks for a picture" in p


def test_mentions_picture():
    screen = P.Screen(rows=((("a0", 14),) * 40,) * 25)
    assert P.mentions_picture(P.screen_caption(screen))
    assert P.mentions_picture("here {P:a0}")
    assert not P.mentions_picture("The Commodore 64 came out in 1982.") and not P.mentions_picture("")


async def test_send_screens_continues_after_a_failed_upload_with_a_notice():
    from app.discord_client import BBSBot

    sent = []

    async def send(*args, **kwargs):
        sent.append((args, kwargs))
        if len(sent) == 1:
            raise RuntimeError("upload failed")

    channel = SimpleNamespace(id=1, send=send)
    screen = P.Screen(rows=((("a0", 1),) * 9,))
    await BBSBot._send_petscii_screens(SimpleNamespace(), SimpleNamespace(channel=channel), [screen, screen])
    assert "file" in sent[0][1]                      # first upload, which failed
    assert "could not be posted" in sent[1][0][0]    # its notice
    assert sent[2][1]["file"].filename == "petscii_9x1_2.png"


# ── Reviewer findings: decimal colours, cut-off pictures, one-line fences ──

def test_colours_ten_to_fifteen_may_be_written_in_decimal():
    text = "{bg:11}\n" + "{p:a0:14}{p:a0:e}{p:a0:10}{p:a0:1}"
    rest, screens = P.extract_screens(text)
    assert rest == P.screen_caption(screens[0])
    assert screens[0].background == 11
    assert [c for _, c in screens[0].rows[0]] == [14, 14, 10, 1]
    assert P.expand_placeholders("{p:a0:14}x", {}, {}) == "x"


@pytest.mark.parametrize("tail", ["{p:a0}{p:a", "{p:a0:1}{p:a0:", "{", "{p:a0}{bg"])
def test_a_last_row_cut_off_mid_placeholder_is_dropped_with_a_note(tail):
    rows = "\n".join(["{p:a0}" * 40] * 7)
    rest, screens = P.extract_screens(f"Here:\n{rows}\n{tail}")
    assert screens[0].size_text == "40x7"
    assert rest == f"Here:\n{P.screen_caption(screens[0])}\n{P.CUT_NOTE}"


def test_text_after_a_screen_is_kept_unless_it_is_a_cut_row():
    rows = "\n".join(["{p:a0}" * 40] * 7)
    for tail in ("Done {like this", "{p:a0} and words", ""):
        rest, screens = P.extract_screens(f"{rows}\n{tail}")
        assert rest == f"{P.screen_caption(screens[0])}\n{tail}"


def test_a_one_line_code_span_does_not_open_a_fence():
    rows = "\n".join(["{p:a0}" * 40] * 7)
    rest, screens = P.extract_screens(f"```{{p:a0}}```\n{rows}")
    assert len(screens) == 1 and rest.startswith("```{p:a0}```\n" + P.CAPTION_PREFIX)


def test_prompt_covers_size_limits_and_the_caption_prefix_is_stable():
    p = P.petscii_prompt(full_screen_fits=True)
    assert "largest that does" in p and "80x50 (4,000 tiles) fits in one reply" in p
    # Without the room for one (a model that writes 8k or 16k tokens, or a
    # turn with no picture budget) the claim is not made.
    assert "no more and no fewer" in p  # a live 80x50 request came back 80x51
    small = P.petscii_prompt()
    assert "fits in one reply" not in small and "largest that does, complete" in small
    # History gating (mentions_picture) reads this prefix from earlier replies.
    assert P.CAPTION_PREFIX == "🖼️ PETSCII picture, "


def test_picture_output_budget_is_bounded():
    from app.llm_client import LLMClient

    client = LLMClient.__new__(LLMClient)
    client._max_tokens = 4096
    client._model_config = SimpleNamespace(max_output_tokens=16000)
    assert client.bounded_output_tokens(None) is None
    assert client.bounded_output_tokens(P.PICTURE_OUTPUT_TOKENS) == 16000
    client._model_config = SimpleNamespace(max_output_tokens=128000)
    assert client.bounded_output_tokens(P.PICTURE_OUTPUT_TOKENS) == 32000
    client._max_tokens = 64000
    assert client.bounded_output_tokens(P.PICTURE_OUTPUT_TOKENS) == 64000


def test_prompt_keeps_a_picture_in_the_reply_not_in_a_file():
    # A live 80x50 request came back as an HTML attachment (v0.31.0).
    p = P.petscii_prompt()
    assert "in the reply itself" in p and "never use a file tool" in p
    assert "Never put a PETSCII picture in a file" in p and "still uses the file tool" in p


# ── Ops #173: plain pictures of any size are posted as tiles ──────────────

def _tiles(*keys):
    return {f"petscii_{k}": _emoji(f"petscii_{k}", _REAL_ID) for k in keys}


def test_plain_pictures_up_to_a_full_screen_are_tiles_and_colour_is_an_image():
    for cols, rows in ((9, 2), (20, 12), (40, 25)):
        _, (screen,) = P.extract_screens("\n".join([_row(cols)] * rows))
        assert screen.emoji, (cols, rows)
    _, (coloured,) = P.extract_screens("\n".join([_row(20, ":7")] * 12))
    assert not coloured.emoji
    _, (asked_image,) = P.extract_screens("{bg:6}\n" + "\n".join([_row(20)] * 12))
    assert not asked_image.emoji
    # Too wide for one embed, or too many messages: an image.
    # (Blank tiles at a row's end cost nothing, so these use a drawn tile.)
    _, (wide,) = P.extract_screens("{p:a9}" * 120)
    _, (tall,) = P.extract_screens("\n".join(["{p:a9}" * 40] * 40))
    assert not wide.emoji and not tall.emoji


def test_a_full_screen_fits_in_the_message_budget_at_real_id_lengths():
    _, (screen,) = P.extract_screens("\n".join(["{p:a9}" * 40] * 25))
    messages = P.emoji_picture_messages(screen, {}, _tiles("a9"))
    assert messages and len(messages) <= P.MAX_EMOJI_PICTURE_MESSAGES
    for embeds in messages:
        assert len(embeds) <= P.MAX_EMBEDS_PER_MESSAGE
        assert sum(len(d) for d in embeds) <= P.MESSAGE_EMBED_LIMIT
        assert all(len(d) <= P.EMBED_DESCRIPTION_LIMIT for d in embeds)
    rows = [row for embeds in messages for d in embeds for row in d.split("\n")]
    assert len(rows) == 25 and all(r.count("<:petscii_a9:") == 40 for r in rows)


def test_tile_rows_drop_trailing_blanks_but_keep_the_left_edge_and_height():
    _, (screen,) = P.extract_screens("\n".join(
        ["{p:a0}{p:a0}{p:a9}{p:a0}{p:a0}" + "{p:a0}" * 5] * 3 + ["{p:a0}" * 10] * 4))
    ((desc,),) = P.emoji_picture_messages(screen, _tiles("a9"), _tiles("a0"))
    rows = desc.split("\n")
    assert len(rows) == 7
    assert rows[0] == f"<:petscii_a0:{_REAL_ID}>" * 2 + f"<:petscii_a9:{_REAL_ID}>"
    assert rows[-1] == f"<:petscii_a0:{_REAL_ID}>"


def test_a_tile_that_cannot_be_sent_falls_back_to_an_image():
    _, (screen,) = P.extract_screens("\n".join(["{p:a9}{p:7b}" * 5] * 7))
    assert screen.emoji
    assert P.emoji_picture_messages(screen, {}, _tiles("a9")) is None


def test_pack_rows_keeps_rows_whole_and_refuses_an_overlong_row():
    rows = ["x" * 1400] * 5
    packed = P.pack_rows(rows)
    assert [len(m) for m in packed] == [2, 1]  # 2 + 1 rows, then 2 rows
    assert [d.count("\n") + 1 for m in packed for d in m] == [2, 2, 1]
    assert P.pack_rows(["x" * (P.EMBED_DESCRIPTION_LIMIT + 1)]) is None
    assert P.pack_rows([]) == []


def test_history_keeps_a_tile_picture_but_captions_an_image():
    pic = "\n".join([_row(20)] * 12)
    coloured = "{bg:0}\n{p:a9:1}"
    text = f"Here:\n{pic}\nand\n{coloured}"
    kept, screens = P.extract_screens(text, keep_emoji=True)
    assert len(screens) == 2
    assert kept == f"Here:\n{pic}\nand\n{P.screen_caption(screens[1])}"
    assert P.mentions_picture(kept)


def test_prompt_makes_tiles_the_default_and_colour_an_image():
    p = P.petscii_prompt()
    assert "posted as emoji tiles too" in p and "default at any size" in p
    assert "Use colour only when the user asks for colour or for an image" in p
    assert "copy its tiles exactly" in p


async def test_send_posts_a_tile_picture_as_embeds():
    import discord
    from app.discord_client import BBSBot

    channel = SimpleNamespace(id=1, send=AsyncMock())
    message = SimpleNamespace(channel=channel, guild=None)
    _, (screen,) = P.extract_screens("\n".join(["{p:a9}" * 40] * 25))
    bot = SimpleNamespace(_petscii_app_tiles=_tiles("a9"))
    await BBSBot._send_petscii_screens(bot, message, [screen])
    calls = channel.send.await_args_list
    assert 1 < len(calls) <= P.MAX_EMOJI_PICTURE_MESSAGES
    embeds = [e for c in calls for e in c.kwargs["embeds"]]
    assert all(isinstance(e, discord.Embed) for e in embeds)
    assert sum(e.description.count("\n") + 1 for e in embeds) == 25

    # Without the tiles it is posted as an image instead.
    channel.send.reset_mock()
    bot = SimpleNamespace(_petscii_app_tiles={})
    await BBSBot._send_petscii_screens(bot, message, [screen])
    (only,) = channel.send.await_args_list
    assert only.kwargs["file"].filename == "petscii_40x25_1.png"


def test_history_keeps_a_wide_tile_picture_whole():
    """PR 99 review: an 80x25 picture is ~12,000 characters of
    placeholders; the history allowance covers the whole picture."""
    import inspect

    import app.discord_client as dc

    assert P.PICTURE_HISTORY_CHARS >= 12_100
    src = inspect.getsource(dc)
    assert "min(len(stored_reply) + 1, petscii.PICTURE_HISTORY_LIMIT)" in src


def test_history_room_covers_every_picture_a_reply_can_hold():
    """PR 99 review: eight 40x25 pictures in one reply are ~48,000
    characters; the history keeps all of them."""
    per_picture = 40 * 25 * 7 + 25
    assert 8 * per_picture < P.PICTURE_HISTORY_LIMIT
    assert P.MAX_SCREENS_PER_REPLY * P.PICTURE_HISTORY_CHARS < P.PICTURE_HISTORY_LIMIT


def test_a_picture_too_big_for_the_history_is_an_image():
    """PR 99 review: posting trims trailing blanks but the history keeps
    them, so a picture whose placeholders would not fit the history
    allowance is rendered as one image, never cut before a recolour."""
    wide = [[("a1", None)] + [(P.BLANK_TILE, None)] * 99 for _ in range(81)]
    assert P._picture_kind(wide, None) == "image"
    screen = [[("a1", None)] * 40 for _ in range(25)]
    assert P._picture_kind(screen, None) == "emoji"


def test_group_context_gets_caption_not_tile_picture():
    """Ops #176: a tile picture stays in the requester's history only.

    The shared group-context buffer gets the captioned reply, so other
    users' prompts never carry a picture's placeholders.
    """
    import inspect

    import app.discord_client as dc

    src = inspect.getsource(dc)
    i = src.index("ctx.messages = append_entry(", src.index("bot_name = self.user.display_name"))
    call = src[i:src.index("buffer_size=", i)]
    assert "petscii.compact_tiles(reply)" in call
    assert "if keeps_picture else stored_reply" in call

    # The caption form carries no tile placeholders; the history form does.
    text = "Look:\n" + "\n".join([_row(40)] * 25) + "\nDone."
    full = P.extract_screens(text, keep_emoji=True)[0]
    caption, (screen,) = P.extract_screens(text)
    assert screen.emoji
    assert "{p:" not in P.compact_tiles(caption)
    assert "{p:" in P.compact_tiles(full)
