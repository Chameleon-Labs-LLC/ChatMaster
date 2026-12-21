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


# ---- ops #64: configured extra aliases (MA / Maestro = CL) ----------------

from app.repo_aliases import (  # noqa: E402
    DEFAULT_EXTRA_ALIASES, aliases_for, parse_extra_aliases,
)


def test_extra_aliases_point_at_the_acronym_or_name():
    cl, cm = _repo("ChameleonLabs"), _repo("ChatMaster")
    alias_map = build_alias_map([cl, cm], DEFAULT_EXTRA_ALIASES)
    assert alias_map["MA"] is cl and alias_map["Maestro"] is cl
    assert aliases_for(cl, alias_map) == ["CL", "MA", "Maestro"]
    by_name = build_alias_map([cl, cm], {"Chat": "chatmaster"})
    assert by_name["Chat"] is cm


def test_extra_aliases_need_their_target_and_never_override():
    cm = _repo("ChatMaster")
    # No CL repository in this list (another server's, or none): no alias.
    assert build_alias_map([cm], DEFAULT_EXTRA_ALIASES) == {"CM": cm}
    cl, qs = _repo("ChameleonLabs"), _repo("QuickStock")
    # An alias equal to an acronym or a repository name is not taken.
    alias_map = build_alias_map([cl, qs, cm], {"QS": "CL", "chatmaster": "CL"})
    assert alias_map["QS"] is qs and "chatmaster" not in alias_map


def test_find_alias_matches_a_word_alias_in_any_case_and_tokens_in_capitals():
    cl = _repo("ChameleonLabs")
    alias_map = build_alias_map([cl], DEFAULT_EXTRA_ALIASES)
    assert find_alias("how does the maestro page work?", alias_map) == "Maestro"
    assert find_alias("check MA for that", alias_map) == "MA"
    assert find_alias("ma said hi", alias_map) is None
    assert find_alias("the maestros arrived", alias_map) is None


def test_parse_extra_aliases():
    assert parse_extra_aliases({"MA": "CL", "Maestro": "CL"}) == {"MA": "CL", "Maestro": "CL"}
    assert parse_extra_aliases({}) == {}
    assert parse_extra_aliases(["MA"]) is None
    assert parse_extra_aliases({"M": "CL"}) is None          # too short
    assert parse_extra_aliases({"TOOLONGCAPS": "CL"}) is None
    assert parse_extra_aliases({"<b>": "CL"}) is None


def test_config_reads_repo_aliases(tmp_path):
    from app.config import AppConfig

    import yaml
    from pathlib import Path

    example = yaml.safe_load(Path("config.example.yaml").read_text(encoding="utf-8"))
    assert example["repo_aliases"] == DEFAULT_EXTRA_ALIASES

    def load(**extra):
        data = {k: v for k, v in example.items() if k != "repo_aliases"}
        # The example's placeholder ids are not numbers.
        data["discord"] = {k: v for k, v in data["discord"].items()
                           if not (isinstance(v, str) and v.startswith("YOUR_"))}
        data.update(extra)
        path = tmp_path / "c.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return AppConfig.load(str(path)).repo_aliases

    assert load() == DEFAULT_EXTRA_ALIASES
    assert load(repo_aliases={}) == {}
    assert load(repo_aliases={"Docs": "ChatMaster"}) == {"Docs": "ChatMaster"}
    assert load(repo_aliases=["MA"]) == DEFAULT_EXTRA_ALIASES
    assert load(repo_aliases=[]) == DEFAULT_EXTRA_ALIASES  # PR 99 review


def test_screening_counts_a_word_alias_in_any_case():
    from app.report_visibility import RestrictedNames

    names = RestrictedNames((), ("CL", "Maestro"))
    assert names.found_in("the MAESTRO page is broken")
    assert names.found_in("maestro login fails")
    assert not names.found_in("cl is lower case")
    assert names.found_in("CL is down")


def test_alias_targets_are_repository_names_not_aliases():
    # PR 99 review: a one-letter or long repository name is a valid target.
    assert parse_extra_aliases({"Docs": "x"}) == {"Docs": "x"}
    assert parse_extra_aliases({"Docs": "a" * 60}) == {"Docs": "a" * 60}
    assert parse_extra_aliases({"Docs": ".."}) is None
    # A falsey value that is not a mapping is an error, not "turn off".
    assert parse_extra_aliases([]) is None
    assert parse_extra_aliases(None) is None
