"""How the Vessel consults what a world knows (``plugins/rift_vessel/knowledge_client.py``).

The Vessel owns the *how* (order of the sources, cache, distilling, network, provenance); a
connector says *what* its world is, as data: a :class:`WorldCard`, a :class:`Subject`, and, for what
only the game can tell, ``inspect``. The design is in
``docs/plugin_platform/vessel_knowledge_design.rst`` (it is still evolving).

No network, no model, no database: the wiki, the web and the distilling are stubs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plugins.rift_vessel import knowledge_client as kc
from plugins.rift_vessel.knowledge_client import (
    KnowledgeSource,
    Subject,
    WorldCard,
    consult,
    consult_for,
    subjects_from_query,
)

WIKI = KnowledgeSource(
    type="mediawiki",
    name="wiki",
    api_url="https://wiki.example/api.php",
    page_url="https://wiki.example/w/",
)
WEB = KnowledgeSource(type="web_search", name="web", site="example.org")
WORLD = KnowledgeSource(type="world")


def card(*sources: KnowledgeSource, version: str = "1.0", style: str = "") -> WorldCard:
    return WorldCard(
        game="Tiny", version=version, kinds=("item",), sources=sources, style=style
    )


class Net:
    """The wiki, the web and the distilling, as stubs that record what they were asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.searched: list[str] = []
        self.fetched: list[str] = []
        self.web: list[str] = []
        self.pages: dict[str, str] = {}
        self.hits: dict[str, list[str]] = {}
        self.web_hits: list[dict[str, str]] = []
        monkeypatch.setattr(kc, "search_wiki", self._search)
        monkeypatch.setattr(kc, "fetch_page_plaintext", self._fetch)
        monkeypatch.setattr(kc, "web_search", self._web)
        monkeypatch.setattr(kc, "summarize", self._summarize)

    async def _search(
        self, source: KnowledgeSource, query: str, limit: int = 3
    ) -> list[str]:
        self.searched.append(query)
        return self.hits.get(query, [])[:limit]

    async def _fetch(
        self, source: KnowledgeSource, title: str, max_chars: int = 6000
    ) -> str:
        self.fetched.append(title)
        return self.pages.get(title, "")

    async def _web(self, query: str, limit: int = 3) -> list[dict[str, str]]:
        self.web.append(query)
        return self.web_hits

    async def _summarize(self, card: WorldCard, title: str, extract: str) -> str:
        return f"summary of {title}"


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    return Net(monkeypatch)


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache"


def seed(
    cache: Path, world: WorldCard, title: str, summary: str, source: str = "wiki"
) -> None:
    kc.write_cache(
        kc.version_dir(cache, world),
        {"title": title, "summary": summary, "url": "u", "source": source},
    )


# ------------------------------------------------------------------ the card


def test_a_card_keeps_only_what_is_well_formed_and_bounded() -> None:
    parsed = WorldCard.from_dict(
        {
            "game": "Skyrim",
            "version": "1.6",
            "kinds": ["Weapon", "SPELL", ""] + ["k"] * 100,
            "sources": [
                {"type": "world"},
                {
                    "type": "mediawiki",
                    "api_url": "https://en.uesp.net/w/api.php",
                    "page_url": "https://en.uesp.net/wiki/",
                },
                {"type": "mediawiki", "api_url": "http://insecure.example/api.php"},
                {"type": "mediawiki"},
                {"type": "ftp", "api_url": "ftp://x"},
                {"type": "web_search", "site": "uesp.net"},
                {
                    "type": "notes",
                    "notes": [
                        {"title": "Iron", "text": "A metal.", "tags": ["Iron"]},
                        {"title": "", "text": "x"},
                    ],
                },
            ],
            "style": "effects, where it is found",
        }
    )
    assert (
        parsed is not None
        and parsed.game == "Skyrim"
        and len(parsed.kinds) <= kc.MAX_KINDS
    )
    assert parsed.kinds[:2] == ("weapon", "spell")
    assert [s.type for s in parsed.sources] == [
        "world",
        "mediawiki",
        "web_search",
        "notes",
    ]
    assert parsed.sources[3].notes == (
        {"title": "Iron", "text": "A metal.", "url": "", "tags": ["iron"]},
    )
    assert parsed.hosts() == {"en.uesp.net"}
    assert (
        WorldCard.from_dict(parsed.to_dict()) == parsed
    )  # it travels as JSON and comes back whole


@pytest.mark.parametrize("raw", [None, "x", {}, {"game": ""}, {"sources": []}])
def test_something_that_is_not_a_card_is_no_card(raw: Any) -> None:
    assert WorldCard.from_dict(raw) is None


def test_a_card_never_makes_the_vessel_hold_more_than_the_bounds_allow() -> None:
    parsed = WorldCard.from_dict(
        {"game": "G", "sources": [{"type": "web_search"}] * 50, "style": "s" * 5000}
    )
    assert (
        parsed is not None
        and len(parsed.sources) == kc.MAX_SOURCES
        and len(parsed.style) <= 300
    )


def test_the_summary_prompt_says_how_the_world_works_never_what_to_do() -> None:
    prompt = card(WIKI, style="Effects and requirements.").build_summary_prompt(
        "Iron", "text", 300
    )
    assert (
        "Tiny" in prompt
        and "Do NOT suggest goals" in prompt
        and "Effects and requirements." in prompt
    )


def test_a_subject_needs_a_name_and_a_query_is_split_without_being_read() -> None:
    assert Subject.from_dict({"id": "0001"}) == Subject(name="0001", id="0001")
    assert Subject.from_dict({"kind": "item"}) is None and Subject.from_dict(3) is None
    assert [
        s.name for s in subjects_from_query("iron ore, stone pickaxe\nfurnace", "ITEM")
    ] == [
        "iron ore",
        "stone pickaxe",
        "furnace",
    ]
    assert (
        subjects_from_query("a, b, c, d, e, f, g")[-1].name == "e"
    )  # a handful at a time


# ----------------------------------------------------------------- the chain


@pytest.mark.asyncio
async def test_the_cache_answers_first_and_asks_nobody(net: Net, cache: Path) -> None:
    world = card(WIKI, WEB, WORLD)
    seed(cache, world, "Iron Ore", "Mine it with a stone pickaxe.")
    notes = await consult(cache, world, [Subject("Iron Ore")], 3)
    assert notes == [
        {
            "title": "Iron Ore",
            "text": "Mine it with a stone pickaxe.",
            "url": "u",
            "source": "wiki",
        }
    ]
    assert net.searched == [] and net.web == []


@pytest.mark.asyncio
async def test_a_miss_is_fetched_distilled_cached_and_served_from_the_cache_next_time(
    net: Net, cache: Path
) -> None:
    world = card(WIKI)
    net.hits["Diamond Ore"] = ["Diamond"]
    net.pages["Diamond"] = "long page"
    first = await consult(cache, world, [Subject("Diamond Ore")], 1)
    assert first == [
        {
            "title": "Diamond",
            "text": "summary of Diamond",
            "url": "https://wiki.example/w/Diamond",
            "source": "wiki",
        }
    ]
    again = await consult(cache, world, [Subject("Diamond")], 1, cache_only=True)
    assert again[0]["text"] == "summary of Diamond"
    assert net.fetched == ["Diamond"]


@pytest.mark.asyncio
async def test_the_automatic_path_never_touches_the_network_the_game_or_the_model(
    net: Net, cache: Path
) -> None:
    async def inspect(subject: Subject) -> dict[str, Any]:
        raise AssertionError("the game was asked")

    world = card(WIKI, WEB, WORLD)
    assert (
        await consult(
            cache, world, [Subject("wood")], 3, cache_only=True, inspect=inspect
        )
        == []
    )
    assert net.searched == [] and net.web == []


@pytest.mark.asyncio
async def test_offline_it_gives_what_is_cached_and_never_raises(
    net: Net, cache: Path
) -> None:
    world = card(WIKI)
    seed(cache, world, "Stone Pickaxe", "Needs wood and cobblestone.")
    assert (await consult(cache, world, [Subject("Stone Pickaxe")], 3))[0][
        "title"
    ] == "Stone Pickaxe"
    assert await consult(cache, world, [Subject("Unknown Thing")], 3) == []
    assert await consult(cache, world, [], 3) == []


@pytest.mark.asyncio
async def test_a_new_game_version_does_not_read_the_notes_of_the_old_one(
    net: Net, cache: Path
) -> None:
    seed(cache, card(WIKI, version="1.0"), "Iron Sword", "Old values.")
    assert (
        await consult(
            cache,
            card(WIKI, version="2.0"),
            [Subject("Iron Sword")],
            3,
            cache_only=True,
        )
        == []
    )
    assert (
        len(
            await consult(
                cache,
                card(WIKI, version="1.0"),
                [Subject("Iron Sword")],
                3,
                cache_only=True,
            )
        )
        == 1
    )


@pytest.mark.asyncio
async def test_the_game_itself_is_asked_first_and_its_answer_is_marked_and_kept(
    net: Net, cache: Path
) -> None:
    asked: list[Subject] = []

    async def inspect(subject: Subject) -> dict[str, Any]:
        asked.append(subject)
        return {"title": "Iron Sword", "text": "Damage 7, weight 9."}

    world = card(WORLD, WIKI)
    notes = await consult(
        cache,
        world,
        [Subject("Iron Sword", kind="weapon", id="0001397E")],
        1,
        inspect=inspect,
    )
    assert notes[0]["source"] == "world" and notes[0]["text"] == "Damage 7, weight 9."
    assert asked[0].id == "0001397E" and net.searched == []
    # kept: the next automatic beat reads it from the cache, marked as the game's own
    cached = await consult(cache, world, [Subject("Iron Sword")], 1, cache_only=True)
    assert cached[0]["source"] == "world"


@pytest.mark.asyncio
async def test_a_game_that_cannot_answer_leaves_the_wiki_to_do_it(
    net: Net, cache: Path
) -> None:
    async def inspect(subject: Subject) -> None:
        raise RuntimeError("the bridge is gone")

    net.hits["Sword"] = ["Sword"]
    net.pages["Sword"] = "page"
    notes = await consult(
        cache, card(WORLD, WIKI), [Subject("Sword")], 1, inspect=inspect
    )
    assert notes[0]["source"] == "wiki"


@pytest.mark.asyncio
async def test_a_world_without_an_inspect_never_lists_it_in_vain(
    net: Net, cache: Path
) -> None:
    net.hits["Sword"] = ["Sword"]
    net.pages["Sword"] = "page"
    assert (await consult(cache, card(WORLD, WIKI), [Subject("Sword")], 1))[0][
        "source"
    ] == "wiki"


@pytest.mark.asyncio
async def test_curated_notes_in_the_card_are_matched_by_tags_and_title_not_by_meaning(
    net: Net, cache: Path
) -> None:
    notes_source = KnowledgeSource.from_dict(
        {
            "type": "notes",
            "notes": [
                {
                    "title": "Smelting",
                    "text": "Ore needs a furnace.",
                    "tags": ["iron_ore"],
                }
            ],
        }
    )
    assert notes_source is not None
    got = await consult(cache, card(notes_source), [Subject("Iron_Ore")], 3)
    assert got == [
        {
            "title": "Smelting",
            "text": "Ore needs a furnace.",
            "url": "",
            "source": "notes",
        }
    ]
    assert (
        await consult(cache, card(notes_source), [Subject("something else")], 3) == []
    )


@pytest.mark.asyncio
async def test_the_connector_says_how_its_world_names_a_thing(
    net: Net, cache: Path
) -> None:
    async def terms(subject: Subject) -> list[str]:
        return ["Oak Log"]

    net.hits["Oak Log"] = ["Log"]
    net.pages["Log"] = "page"
    notes = await consult(cache, card(WIKI), [Subject("oak_log")], 1, terms=terms)
    assert notes[0]["title"] == "Log" and net.searched[0] == "Oak Log"


@pytest.mark.asyncio
async def test_the_web_is_the_last_resort_and_asked_once(net: Net, cache: Path) -> None:
    net.web_hits = [
        {"title": "A guide", "text": "how it works", "url": "https://example.org/g"}
    ]
    other = KnowledgeSource(type="web_search", name="again")
    notes = await consult(cache, card(WIKI, WEB, other), [Subject("furnace")], 1)
    assert notes[0]["source"] == "web" and notes[0]["url"] == "https://example.org/g"
    assert net.web == ["Tiny furnace site:example.org"], "one web source is enough"


@pytest.mark.asyncio
async def test_the_wiki_wins_over_the_web_when_it_has_the_page(
    net: Net, cache: Path
) -> None:
    net.hits["furnace"] = ["Furnace"]
    net.pages["Furnace"] = "page"
    net.web_hits = [{"title": "Blog", "text": "x", "url": "u"}]
    notes = await consult(cache, card(WIKI, WEB), [Subject("furnace")], 1)
    assert [n["source"] for n in notes] == ["wiki"] and net.web == []


@pytest.mark.asyncio
async def test_the_limit_and_the_order_of_the_subjects_are_kept_and_no_note_repeats(
    net: Net, cache: Path
) -> None:
    world = card(WIKI)
    for title in ("Alpha", "Beta", "Gamma"):
        seed(cache, world, title, f"about {title}")
    notes = await consult(
        cache,
        world,
        [Subject("Beta"), Subject("Alpha"), Subject("Beta"), Subject("Gamma")],
        2,
        cache_only=True,
    )
    assert [n["title"] for n in notes] == ["Beta", "Alpha"]


# ---------------------------------------------------- what an extension may reach


@pytest.mark.asyncio
async def test_an_extension_reaches_only_the_hosts_its_manifest_declares(
    net: Net, cache: Path
) -> None:
    net.hits["Sword"] = ["Sword"]
    net.pages["Sword"] = "page"
    world = card(WIKI)
    assert (
        await consult(
            cache, world, [Subject("Sword")], 1, allowed_hosts={"other.example"}
        )
        == []
    )
    assert net.searched == []
    assert (
        await consult(
            cache, world, [Subject("Sword")], 1, allowed_hosts={"wiki.example"}
        )
    )[0]["source"] == "wiki"
    assert (
        await consult(
            cache / "w", world, [Subject("Sword")], 1, allowed_hosts={"*.example"}
        )
    )[0]["source"] == "wiki"


@pytest.mark.asyncio
async def test_a_connector_of_the_core_is_not_held_to_a_manifest(
    net: Net, cache: Path
) -> None:
    net.hits["Sword"] = ["Sword"]
    net.pages["Sword"] = "page"
    assert (
        len(await consult(cache, card(WIKI), [Subject("Sword")], 1, allowed_hosts=None))
        == 1
    )


# ------------------------------------------------------ the Vessel's side of a connector


class Connector:
    def __init__(self, world: Any, hosts: set[str] | None = None) -> None:
        self._world, self.knowledge_hosts = world, hosts
        self.inspected: list[Any] = []

    def describe_world(self) -> Any:
        return self._world

    async def inspect(self, subject: Subject) -> dict[str, Any]:
        self.inspected.append(subject)
        return {"title": subject.name, "text": "live"}


@pytest.mark.asyncio
async def test_the_vessel_consults_the_world_of_a_connector_with_its_own_cache(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kc, "cache_root", lambda: tmp_path / "k")
    connector = Connector({"game": "Tiny", "sources": [{"type": "world"}]})
    notes = await consult_for("tiny", connector, [{"name": "Torch"}], limit=2)
    assert notes[0]["source"] == "world" and connector.inspected[0].name == "Torch"
    assert (tmp_path / "k" / "tiny").is_dir(), "one folder per connector"


@pytest.mark.asyncio
async def test_a_connector_with_no_card_or_no_source_consults_nothing(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kc, "cache_root", lambda: tmp_path / "k")
    assert await consult_for("t", Connector(None), [{"name": "x"}]) == []
    assert (
        await consult_for("t", Connector({"game": "G", "sources": []}), [{"name": "x"}])
        == []
    )
    assert await consult_for("t", SimpleNamespace(), [{"name": "x"}]) == []
    assert (
        await consult_for(
            "t",
            Connector({"game": "G", "sources": [{"type": "world"}]}),
            [{"kind": "item"}, 3],
        )
        == []
    )


@pytest.mark.asyncio
async def test_an_extension_connector_is_held_to_its_declared_hosts(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kc, "cache_root", lambda: tmp_path / "k")
    net.hits["Sword"] = ["Sword"]
    net.pages["Sword"] = "page"
    wiki = {"type": "mediawiki", "api_url": "https://wiki.example/api.php"}
    held = Connector({"game": "G", "sources": [wiki]}, hosts={"elsewhere.example"})
    assert await consult_for("t", held, [{"name": "Sword"}]) == []
    allowed = Connector({"game": "G", "sources": [wiki]}, hosts={"wiki.example"})
    assert len(await consult_for("t", allowed, [{"name": "Sword"}])) == 1


# ------------------------------------------------------- the Vessel's verb and its prompt


def _plugin(monkeypatch: pytest.MonkeyPatch, world: str, connector: Any) -> Any:
    from tests.test_vessel_world_verbs import _plugin_in

    return _plugin_in(monkeypatch, world, connector)


def _consulting(sources: list[dict[str, Any]], core_verbs: Any = None) -> Any:
    return SimpleNamespace(
        core_verbs=core_verbs,
        get_world_actions=lambda: {},
        core_verb_descriptions={},
        describe_world=lambda: {"game": "Tiny", "sources": sources},
    )


def test_the_verb_is_offered_to_a_world_with_something_to_consult_and_to_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_vessel_world_verbs import _offered

    consulting = _plugin(monkeypatch, "tiny", _consulting([{"type": "world"}]))
    offered = _offered(consulting, "tiny")
    assert "lookup_knowledge" in offered
    assert offered["lookup_knowledge"]["required_fields"] == ["query"]
    assert "tiny world" in offered["lookup_knowledge"]["description"]
    # a world that restricts itself to a few verbs still gets it: it is the Vessel's own
    narrow = _plugin(
        monkeypatch,
        "tiny",
        _consulting([{"type": "world"}], core_verbs=frozenset({"say"})),
    )
    assert "lookup_knowledge" in _offered(narrow, "tiny")
    for connector in (
        _consulting([]),
        SimpleNamespace(
            core_verbs=None, get_world_actions=lambda: {}, core_verb_descriptions={}
        ),
    ):
        assert "lookup_knowledge" not in _offered(
            _plugin(monkeypatch, "tiny", connector), "tiny"
        )


@pytest.mark.asyncio
async def test_the_verb_is_the_vessels_and_never_reaches_the_connector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugins.rift_vessel import vessel_plugin as plugin_mod

    connector = _consulting([{"type": "world"}])
    connector.act = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("the connector was asked to act")
    )
    plugin = _plugin(monkeypatch, "tiny", connector)
    asked: list[tuple[Any, ...]] = []

    async def fake(
        name: str,
        conn: Any,
        subjects: list[Any],
        limit: int = 3,
        *,
        cache_only: bool = False,
    ) -> list[dict[str, Any]]:
        asked.append(
            (
                name,
                [s.name for s in subjects],
                [s.kind for s in subjects],
                limit,
                cache_only,
            )
        )
        return [
            {"title": "Torch", "text": "Gives light.", "url": "", "source": "world"}
        ]

    async def no_log(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(kc, "consult_for", fake)
    monkeypatch.setattr(plugin, "_log_outbound_action", no_log)
    monkeypatch.setattr(
        plugin_mod.VesselPlugin, "_active_connector_name", "tiny", raising=False
    )
    result = await plugin.act(
        "lookup_knowledge",
        {"query": "Torch, Bow", "kind": "item", "limit": 2},
        connector_name="tiny",
    )
    assert (
        result.ok
        and result.data["notes"][0]["source"] == "world"
        and result.data["query"] == "Torch, Bow"
    )
    assert asked == [("tiny", ["Torch", "Bow"], ["item", "item"], 2, False)], (
        "live, not cache-only"
    )


@pytest.mark.asyncio
async def test_a_failing_consultation_is_an_answer_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = _plugin(monkeypatch, "tiny", _consulting([{"type": "world"}]))

    async def boom(*a: Any, **k: Any) -> list[Any]:
        raise RuntimeError("down")

    monkeypatch.setattr(kc, "consult_for", boom)
    result = await plugin._act_lookup_knowledge("tiny", object(), {"query": "x"})
    assert not result.ok and result.detail == "knowledge lookup failed"


@pytest.mark.asyncio
async def test_the_world_state_is_filled_from_the_cache_with_the_subjects_the_connector_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugins.rift_vessel import vessel_plugin as plugin_mod

    plugin = _plugin(monkeypatch, "tiny", _consulting([{"type": "world"}]))
    calls: list[tuple[Any, ...]] = []

    async def fake(
        name: str,
        conn: Any,
        subjects: list[Any],
        limit: int = 3,
        *,
        cache_only: bool = False,
    ) -> list[dict[str, Any]]:
        calls.append((name, subjects, limit, cache_only))
        return [{"title": "Torch", "text": "light", "url": "", "source": "wiki"}]

    monkeypatch.setattr(kc, "consult_for", fake)
    values = {"VESSEL_KNOWLEDGE_ENABLED": True, "VESSEL_KNOWLEDGE_MAX_SNIPPETS": 3}
    monkeypatch.setattr(
        plugin_mod.config_registry,
        "get_value",
        lambda key, default=None, **kw: values.get(key, default),
    )
    state = SimpleNamespace(
        extra={
            "subjects": [{"name": "torch"}],
            "knowledge": [{"title": "Stage", "text": "s"}],
        }
    )
    await plugin._add_knowledge("tiny", object(), state)
    assert [n["title"] for n in state.extra["knowledge"]] == ["Stage", "Torch"], (
        "the connector's own facts stay, first"
    )
    assert calls == [("tiny", [{"name": "torch"}], 3, True)], "cache only, capped"
    # switched off, or nothing named: left as it was
    values["VESSEL_KNOWLEDGE_ENABLED"] = False
    off = SimpleNamespace(extra={"subjects": [{"name": "torch"}]})
    await plugin._add_knowledge("tiny", object(), off)
    await plugin._add_knowledge("tiny", object(), SimpleNamespace(extra={}))
    assert "knowledge" not in off.extra and len(calls) == 1
