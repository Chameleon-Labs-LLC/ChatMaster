"""Acronyms for indexed repositories (ops issue 138)."""
import pytest

from app.discord_client import BBSBot
from app.prompt_tools import indexed_repos_context
from app.repo_aliases import alias_for, build_alias_map, derive_acronym, find_alias


@pytest.mark.parametrize("name,expected", [
    ("ChatMaster", "CM"),
    ("ImageAI", "IAI"),
    ("QuickStock", "QS"),
    ("HealthCheck", "HC"),
    ("RealtyShield", "RS"),
    ("ChameleonLabs", "CL"),
    ("ChatMaster-ops", "CMO"),
    ("synth-blaster", "SB"),
    (".claude_code", "CC"),
    ("HTTPServer", "HS"),
    ("web3-app", "W3A"),
    ("chatmaster", None),          # one word: no initials
    ("Open-Kit", None),            # OK is an ordinary word
    ("a-b-c-d-e-f-g", None),       # too long
    ("", None),
    (None, None),
])
def test_derive_acronym(name, expected):
    assert derive_acronym(name) == expected


def _repo(name):
    return {"repo_name": name, "repo_url": f"https://github.com/acme/{name}"}


def test_alias_map_drops_ambiguous_and_name_clashes():
    image, stock, sheet, cm = _repo("ImageAI"), _repo("QuickStock"), _repo("QuickSheet"), _repo("ChatMaster")
    named_cm = _repo("cm")
    alias_map = build_alias_map([image, stock, sheet, cm, named_cm, {"repo_name": None}, "junk"])
    assert alias_map == {"IAI": image}          # QS is shared; CM is another repo's name
    assert alias_for(image, alias_map) == "IAI"
    assert alias_for(stock, alias_map) is None


def test_find_alias_needs_capitals_and_a_whole_word():
    alias_map = build_alias_map([_repo("ImageAI"), _repo("ChatMaster")])
    assert find_alias("how does IAI resize images?", alias_map) == "IAI"
    assert find_alias("(CM) is slow", alias_map) == "CM"
    assert find_alias("how does iai resize images, cm?", alias_map) is None
    assert find_alias("the CMS and XIAI and IAI_2 tools", alias_map) is None
    assert find_alias("", alias_map) is None


def test_detect_repo_reference_resolves_an_acronym():
    repos = [_repo("ImageAI"), _repo("ChatMaster")]
    detect = BBSBot._detect_repo_reference
    assert detect(None, "how does IAI resize images?", repos) == (
        "ImageAI", "https://github.com/acme/ImageAI")
    assert detect(None, "tell me about chatmaster", repos)[0] == "ChatMaster"
    assert detect(None, "i am tired", repos) is None
    # Only the repositories passed in count: another server's are not here.
    assert detect(None, "how does IAI work?", [_repo("ChatMaster")]) is None


def test_prompt_explains_short_names_only_when_present():
    lines = ["• ImageAI [short name: IAI] (https://github.com/acme/ImageAI)"]
    with_tools = indexed_repos_context(lines, True, has_aliases=True)
    assert "short name in brackets" in with_tools and "repo_url" in with_tools
    without_tools = indexed_repos_context(lines, False, has_aliases=True)
    assert "short name in brackets" in without_tools
    assert "search_codebase" not in without_tools and "repo_url" not in without_tools
    assert "short name in brackets" not in indexed_repos_context(lines, True)
    assert indexed_repos_context(["x"], False) == indexed_repos_context(["x"], False, has_aliases=False)
