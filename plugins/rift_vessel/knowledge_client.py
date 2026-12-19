# plugins/rift_vessel/knowledge_client.py
"""How the Rift Vessel consults what a world knows (world-agnostic mechanism).

*In evolution:* the design is in ``docs/plugin_platform/vessel_knowledge_design.rst`` and may
change as the Vessel grows. The split is this. The Vessel knows **how to consult**: the order of
the sources, the cache, the one-time distilling of a page into a short note (only the Core can run
the model), the network and its limits, where a note came from. A connector says **what its world
is and where its truth is**, as data: a :class:`WorldCard` (the game, its version, the kinds of
thing in it, the :class:`KnowledgeSource` s to consult, a line of style), a :class:`Subject` to look
up, and, for what only the game can tell, the live ``inspect`` answer.

For a subject :func:`consult` tries, until there are enough notes:

``cache`` (keyed by game version) → ``world`` (the game itself, live) → ``notes`` (curated, in the
card) → each ``mediawiki`` → ``web_search``.

Every note that is not the game's own is distilled once and cached. Notes carry where they came
from (``source``: ``world``, ``notes``, ``wiki``, ``web``). The Vessel never interprets a kind or an
id: it passes them along and uses them as labels and cache keys.

Fail-safe: offline or on any error, :func:`consult` degrades to what is cached (possibly nothing) and
never raises into the caller, so an automatic beat is never held up by it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import aiohttp

from core.config_manager import config_registry
from core.logging_utils import log_debug, log_warning

LOG_PREFIX = "[vessel_knowledge]"

SOURCE_TYPES = ("world", "notes", "mediawiki", "web_search")
#: What a card may carry, so a connector cannot make the Vessel hold or send an unbounded blob.
MAX_KINDS = 40
MAX_SOURCES = 8
MAX_NOTES = 200
MAX_TEXT = 4000
MAX_FIELD = 200


def _text(value: Any, limit: int = MAX_FIELD) -> str:
    return str(value or "").strip()[:limit]


# ---------------------------------------------------------------------------
# What a connector says
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Subject:
    """A thing to look up, in the world's own terms. The Vessel searches by ``name``."""

    name: str
    kind: str = ""
    id: str = ""
    origin: str = ""

    @classmethod
    def from_dict(cls, raw: Any) -> "Subject | None":
        if isinstance(raw, Subject):
            return raw
        if not isinstance(raw, dict):
            return None
        name = _text(raw.get("name") or raw.get("id"))
        if not name:
            return None
        return cls(
            name=name,
            kind=_text(raw.get("kind"), 40).lower(),
            id=_text(raw.get("id")),
            origin=_text(raw.get("origin")),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "kind": self.kind,
            "id": self.id,
            "origin": self.origin,
        }


@dataclass(frozen=True)
class KnowledgeSource:
    """One place to consult. ``world`` asks the connector; the others the Vessel runs itself."""

    type: str
    name: str = ""
    api_url: str = ""  # mediawiki: the api.php endpoint
    page_url: str = ""  # mediawiki: prefix of a human page link
    site: str = ""  # web_search: limit the search to this site
    user_agent: str = "SynthRiftVessel/1.0"
    notes: tuple[dict[str, Any], ...] = ()  # notes: {title, text, tags?, url?}

    @classmethod
    def from_dict(cls, raw: Any) -> "KnowledgeSource | None":
        if isinstance(raw, KnowledgeSource):
            return raw
        if not isinstance(raw, dict) or raw.get("type") not in SOURCE_TYPES:
            return None
        kind = str(raw["type"])
        api_url = _text(raw.get("api_url"), 500)
        if kind == "mediawiki" and not api_url.startswith("https://"):
            return None  # only https, and a wiki without an API is no wiki
        entries: list[dict[str, Any]] = []
        for item in (raw.get("notes") or [])[:MAX_NOTES] if kind == "notes" else []:
            if (
                isinstance(item, dict)
                and _text(item.get("title"))
                and _text(item.get("text"))
            ):
                entries.append(
                    {
                        "title": _text(item["title"]),
                        "text": _text(item["text"], MAX_TEXT),
                        "url": _text(item.get("url"), 500),
                        "tags": [
                            _text(t, 40).lower()
                            for t in (item.get("tags") or [])[:20]
                            if t
                        ],
                    }
                )
        return cls(
            type=kind,
            name=_text(raw.get("name"), 80),
            api_url=api_url if kind == "mediawiki" else "",
            page_url=_text(raw.get("page_url"), 500) if kind == "mediawiki" else "",
            site=_text(raw.get("site"), 120) if kind == "web_search" else "",
            user_agent=_text(raw.get("user_agent"), 120) or "SynthRiftVessel/1.0",
            notes=tuple(entries),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type, "name": self.name}
        if self.type == "mediawiki":
            out.update(
                api_url=self.api_url, page_url=self.page_url, user_agent=self.user_agent
            )
        if self.type == "web_search" and self.site:
            out["site"] = self.site
        if self.type == "notes":
            out["notes"] = [dict(n) for n in self.notes]
        return out

    @property
    def host(self) -> str:
        return (urlparse(self.api_url).hostname or "").lower()


@dataclass(frozen=True)
class WorldCard:
    """What a connector tells the Vessel about its world (data only, bounded)."""

    game: str
    version: str = ""
    kinds: tuple[str, ...] = ()
    sources: tuple[KnowledgeSource, ...] = ()
    style: str = ""

    @classmethod
    def from_dict(cls, raw: Any) -> "WorldCard | None":
        if isinstance(raw, WorldCard):
            return raw
        if not isinstance(raw, dict) or not _text(raw.get("game")):
            return None
        sources = [
            s
            for s in (
                KnowledgeSource.from_dict(x)
                for x in (raw.get("sources") or [])[:MAX_SOURCES]
            )
            if s is not None
        ]
        return cls(
            game=_text(raw["game"], 80),
            version=_text(raw.get("version"), 40),
            kinds=tuple(
                _text(k, 40).lower() for k in (raw.get("kinds") or [])[:MAX_KINDS] if k
            ),
            sources=tuple(sources),
            style=_text(raw.get("style"), 300),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "game": self.game,
            "version": self.version,
            "kinds": list(self.kinds),
            "sources": [s.to_dict() for s in self.sources],
            "style": self.style,
        }

    def has_sources(self) -> bool:
        return bool(self.sources)

    def hosts(self) -> set[str]:
        return {s.host for s in self.sources if s.type == "mediawiki" and s.host}

    def build_summary_prompt(self, title: str, text: str, limit: int) -> str:
        style = f" {self.style.rstrip('.')}." if self.style else ""
        return (
            f"You are distilling a {self.game} reference page into a compact factual note for "
            "a game-playing agent. State only how the game works. Do NOT suggest goals or what "
            f"to do.{style} Be terse and factual, at most {limit} characters, plain text (no "
            f"markdown, no bullets).\n\nPage: {title}\n\n{text[:4000]}"
        )


#: ``(subject) -> a note {title, text, url?}`` or ``None``: what the game says live.
Inspect = Callable[[Subject], Awaitable[dict[str, Any] | None]]
#: ``(subject) -> titles to search``: how the world names the thing.
Terms = Callable[[Subject], Awaitable[list[str]]]


# ---------------------------------------------------------------------------
# Config helpers (all fail-safe, keyword-free)
# ---------------------------------------------------------------------------
def _cfg_bool(key: str, default: bool) -> bool:
    try:
        return bool(
            config_registry.get_value(
                key, default, group="plugins", component="vessel_plugin"
            )
        )
    except Exception:  # pragma: no cover - defensive
        return default


def _cfg_int(key: str, default: int, lo: int, hi: int) -> int:
    try:
        val = int(
            config_registry.get_value(
                key, default, group="plugins", component="vessel_plugin"
            )
        )
    except (TypeError, ValueError):
        val = default
    return max(lo, min(hi, val))


def is_live_fetch_enabled() -> bool:
    """Whether the client may hit the network at all (default True)."""
    return _cfg_bool("VESSEL_KNOWLEDGE_LIVE_FETCH", True)


def is_web_fallback_enabled() -> bool:
    """Whether the generic web-search fallback is allowed (default True)."""
    return _cfg_bool("VESSEL_KNOWLEDGE_WEB_FALLBACK", True)


def fetch_timeout_sec() -> float:
    """Per-request HTTP timeout in seconds (default 4, clamped 1..30)."""
    return float(_cfg_int("VESSEL_KNOWLEDGE_FETCH_TIMEOUT_SEC", 4, 1, 30))


def summary_max_chars() -> int:
    """Max length of a distilled page summary (default 600, clamped 120..4000)."""
    return _cfg_int("VESSEL_KNOWLEDGE_SUMMARY_MAX_CHARS", 600, 120, 4000)


# ---------------------------------------------------------------------------
# Disk cache
# ---------------------------------------------------------------------------
def slug(title: str) -> str:
    """Return a filesystem-safe slug for a page title (keyword-free, structural)."""
    s = re.sub(r"[^a-z0-9]+", "_", str(title or "").lower()).strip("_")
    return s or "page"


def _cache_path(cache_dir: Path, title: str) -> Path:
    return cache_dir / f"{slug(title)}.json"


def read_cache(cache_dir: Path, title: str) -> dict[str, Any] | None:
    """Return a cached page record, or ``None`` if absent/unreadable."""
    path = _cache_path(cache_dir, title)
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:  # pragma: no cover - defensive
        log_debug(f"{LOG_PREFIX} cache read failed for {title!r}: {exc}")
        return None


def write_cache(cache_dir: Path, record: dict[str, Any]) -> None:
    """Persist a page record. Best-effort — a failure is logged, never raised."""
    title = str(record.get("title") or "")
    if not title:
        return
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _cache_path(cache_dir, title).write_text(
            json.dumps(record, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:  # pragma: no cover - defensive
        log_debug(f"{LOG_PREFIX} cache write failed for {title!r}: {exc}")


def _read_cache_by_path(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # pragma: no cover - defensive
        return None


def cached_titles_matching(cache_dir: Path, query: str, limit: int) -> list[str]:
    """Return cached page titles whose slug shares a token with ``query``.

    Offline / cache-first matching only — matches on structural tokens
    (block/item ids), never natural-language keywords.
    """
    tokens = {tok for tok in slug(query).split("_") if tok}
    if not tokens:
        return []
    matches: list[str] = []
    try:
        if not cache_dir.is_dir():
            return []
        for path in cache_dir.glob("*.json"):
            stem_tokens = set(path.stem.split("_"))
            if tokens & stem_tokens:
                rec = _read_cache_by_path(path)
                if rec and rec.get("title"):
                    matches.append(str(rec["title"]))
            if len(matches) >= limit:
                break
    except Exception as exc:  # pragma: no cover - defensive
        log_warning(f"{LOG_PREFIX} cache scan failed: {exc}")
    return matches[:limit]


# ---------------------------------------------------------------------------
# Live MediaWiki API (generic: the endpoint comes from the card's source)
# ---------------------------------------------------------------------------
async def search_wiki(source: KnowledgeSource, query: str, limit: int = 3) -> list[str]:
    """Return up to ``limit`` matching page titles for ``query`` on ``source``.

    Best-effort: ``[]`` on any error, when live fetch is disabled, when the source has no API
    or when the query is empty.
    """
    q = str(query or "").strip()
    if not q or not source.api_url or not is_live_fetch_enabled():
        return []
    lim = max(1, min(10, int(limit) if isinstance(limit, int) else 3))
    params = {
        "action": "query",
        "list": "search",
        "srsearch": q,
        "srlimit": str(lim),
        "format": "json",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=fetch_timeout_sec())
        async with aiohttp.ClientSession(
            timeout=timeout, headers={"User-Agent": source.user_agent}
        ) as session:
            async with session.get(source.api_url, params=params) as resp:
                if resp.status != 200:
                    log_debug(f"{LOG_PREFIX} search HTTP {resp.status} for {q!r}")
                    return []
                data = await resp.json()
        hits = data.get("query", {}).get("search", []) if isinstance(data, dict) else []
        titles = [
            str(h.get("title")) for h in hits if isinstance(h, dict) and h.get("title")
        ]
        return titles[:lim]
    except Exception as exc:  # pragma: no cover - network/offline
        log_debug(f"{LOG_PREFIX} search failed for {q!r}: {exc}")
        return []


async def fetch_page_plaintext(
    source: KnowledgeSource, title: str, max_chars: int = 6000
) -> str:
    """Return the plaintext extract of a wiki page, or ``""`` on any failure."""
    t = str(title or "").strip()
    if not t or not source.api_url or not is_live_fetch_enabled():
        return ""
    params = {
        "action": "query",
        "prop": "extracts",
        "explaintext": "1",
        "titles": t,
        "format": "json",
        "redirects": "1",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=fetch_timeout_sec())
        async with aiohttp.ClientSession(
            timeout=timeout, headers={"User-Agent": source.user_agent}
        ) as session:
            async with session.get(source.api_url, params=params) as resp:
                if resp.status != 200:
                    log_debug(f"{LOG_PREFIX} fetch HTTP {resp.status} for {t!r}")
                    return ""
                data = await resp.json()
        pages = data.get("query", {}).get("pages", {}) if isinstance(data, dict) else {}
        for _pid, page in (pages or {}).items():
            if isinstance(page, dict):
                extract = str(page.get("extract") or "").strip()
                if extract:
                    return extract[: max(0, int(max_chars))]
        return ""
    except Exception as exc:  # pragma: no cover - network/offline
        log_debug(f"{LOG_PREFIX} fetch failed for {t!r}: {exc}")
        return ""


def _page_url(source: KnowledgeSource, title: str) -> str:
    if not source.page_url:
        return ""
    return source.page_url + str(title).replace(" ", "_")


# ---------------------------------------------------------------------------
# Generic web-search fallback (reuses the project's web_search stack)
# ---------------------------------------------------------------------------
async def web_search(query: str, limit: int = 3) -> list[dict[str, str]]:
    """Return up to ``limit`` generic web results as ``{title, text, url}``.

    Delegates to the existing ``plugins.web_search`` stack (SearXNG → Tavily). Best-effort: ``[]``
    when live fetch or the web fallback is disabled, when the stack is not configured, or on any
    error. The raw snippet/page text is returned as ``text``; the caller distils and caches it.
    """
    q = str(query or "").strip()
    if not q or not is_live_fetch_enabled() or not is_web_fallback_enabled():
        return []
    lim = max(1, min(10, int(limit) if isinstance(limit, int) else 3))
    try:
        from plugins.web_search.search_engine import collect_valid_results

        results = await collect_valid_results(q, min_valid=lim)
    except Exception as exc:  # pragma: no cover - network/offline/not configured
        log_debug(f"{LOG_PREFIX} web fallback failed for {q!r}: {exc}")
        return []
    notes: list[dict[str, str]] = []
    for hit in results[:lim]:
        if not isinstance(hit, dict):
            continue
        title = str(hit.get("title") or "").strip()
        url = str(hit.get("url") or "").strip()
        text = str(hit.get("page") or hit.get("snippet") or "").strip()
        if not title or not text:
            continue
        notes.append({"title": title, "text": text, "url": url})
    return notes


# ---------------------------------------------------------------------------
# One-shot LLM summary (paid once per page, then cached)
# ---------------------------------------------------------------------------
async def summarize(card: WorldCard, title: str, extract: str) -> str:
    """Distil a page/result extract into a short factual note via Cortex.

    Runs once per page (the result is cached). Best-effort: on any failure it falls back to a
    plain truncation of the extract, so a note is still returned.
    """
    limit = summary_max_chars()
    text = str(extract or "").strip()
    if not text:
        return ""
    try:
        from core.config import get_active_cortex_engine
        from core.cortex_registry import get_cortex_registry

        active = await get_active_cortex_engine(scope="vessel")
        registry = get_cortex_registry()
        engine = registry.get_engine(active) or registry.load_engine(active)
        if engine is None or not hasattr(engine, "generate_response"):
            raise RuntimeError("no cortex engine available")
        result = await engine.generate_response(
            card.build_summary_prompt(title, text, limit)
        )
        summary = str(result or "").strip()
        if summary:
            return summary[:limit]
    except Exception as exc:  # pragma: no cover - engine/offline
        log_debug(f"{LOG_PREFIX} summary failed for {title!r}: {exc}")
    return text[:limit]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def version_dir(cache_dir: Path, card: WorldCard) -> Path:
    """Where this game version's notes are cached (a new version never reads the old one's)."""
    return cache_dir / slug(card.version or "any")


def _note(title: Any, text: Any, url: Any, source: str) -> dict[str, Any]:
    return {
        "title": str(title),
        "text": str(text),
        "url": str(url or ""),
        "source": source,
    }


def _tags_match(entry: dict[str, Any], tokens: set[str]) -> bool:
    tags = {str(t).lower() for t in entry.get("tags") or []}
    return bool(tokens & tags) or any(
        tok in str(entry.get("title", "")).lower() for tok in tokens
    )


def _allowed(source: KnowledgeSource, allowed_hosts: set[str] | None) -> bool:
    """A source of an extension may only reach the hosts its manifest declares."""
    if allowed_hosts is None or source.type != "mediawiki":
        return True
    host = source.host
    return any(
        host == allowed or (allowed.startswith("*.") and host.endswith(allowed[1:]))
        for allowed in allowed_hosts
    )


async def consult(
    cache_dir: Path,
    card: WorldCard,
    subjects: list[Subject],
    limit: int = 3,
    *,
    cache_only: bool = False,
    inspect: Inspect | None = None,
    terms: Terms | None = None,
    allowed_hosts: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return up to ``limit`` notes about ``subjects`` (``{title, text, url, source}``).

    ``cache_only`` is the automatic-beat path: only the cache, never the network, the game or the
    model. ``allowed_hosts`` (``None``: no restriction, for a connector that lives in the Core)
    limits the wikis to the hosts an extension's manifest declares. Never raises.
    """
    lim = max(1, min(10, int(limit) if isinstance(limit, int) else 3))
    cache = version_dir(cache_dir, card)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(note: dict[str, Any]) -> bool:
        key = slug(note["title"])
        if key in seen or not str(note.get("text") or "").strip():
            return False
        seen.add(key)
        found.append(note)
        return len(found) >= lim

    for subject in subjects:
        if len(found) >= lim:
            break
        try:
            await _consult_one(
                cache,
                card,
                subject,
                lim - len(found),
                cache_only,
                inspect,
                terms,
                allowed_hosts,
                add,
            )
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"{LOG_PREFIX} consulting {subject.name!r} failed: {exc}")
    return found[:lim]


async def _consult_one(
    cache: Path,
    card: WorldCard,
    subject: Subject,
    room: int,
    cache_only: bool,
    inspect: Inspect | None,
    terms: Terms | None,
    allowed_hosts: set[str] | None,
    add: Callable[[dict[str, Any]], bool],
) -> None:
    # --- cache (always first: offline-safe and instant) --------------------
    titles = [subject.name, *cached_titles_matching(cache, subject.name, room)]
    for index, title in enumerate(titles):
        record = read_cache(cache, title)
        if record and record.get("summary"):
            full = add(
                _note(
                    record.get("title", title),
                    record["summary"],
                    record.get("url"),
                    record.get("source") or "cache",
                )
            )
            # The page named like the subject is its answer: nothing else is asked for it.
            if full or index == 0:
                return
    if cache_only:
        return

    # --- the game itself, live ---------------------------------------------
    if inspect is not None and any(s.type == "world" for s in card.sources):
        try:
            told = await inspect(subject)
        except Exception as exc:  # noqa: BLE001 - a game that cannot answer is no answer
            log_debug(
                f"{LOG_PREFIX} the game could not inspect {subject.name!r}: {exc}"
            )
            told = None
        if isinstance(told, dict) and str(told.get("text") or "").strip():
            title = str(told.get("title") or subject.name)
            text = str(told["text"]).strip()[: summary_max_chars()]
            write_cache(
                cache,
                {
                    "title": title,
                    "summary": text,
                    "url": told.get("url", ""),
                    "source": "world",
                },
            )
            if add(_note(title, text, told.get("url"), "world")):
                return

    # --- curated notes carried in the card -----------------------------------
    tokens = {t for t in re.split(r"\s+", f"{subject.name} {subject.id}".lower()) if t}
    for source in card.sources:
        if source.type != "notes":
            continue
        for entry in source.notes:
            if _tags_match(entry, tokens) and add(
                _note(entry["title"], entry["text"], entry.get("url"), "notes")
            ):
                return

    # --- each wiki, in the order the card declares them ------------------------
    queries = [subject.name]
    if terms is not None:
        try:
            queries = [*(await terms(subject) or []), subject.name]
        except Exception as exc:  # noqa: BLE001
            log_debug(f"{LOG_PREFIX} terms for {subject.name!r} failed: {exc}")
    for source in card.sources:
        if source.type != "mediawiki" or not _allowed(source, allowed_hosts):
            continue
        for query in dict.fromkeys(q for q in queries if q):
            for title in await search_wiki(source, query, limit=2):
                cached = read_cache(cache, title)
                if cached and cached.get("summary"):
                    if add(
                        _note(
                            cached.get("title", title),
                            cached["summary"],
                            cached.get("url"),
                            "wiki",
                        )
                    ):
                        return
                    continue
                extract = await fetch_page_plaintext(source, title)
                if not extract:
                    continue
                summary = await summarize(card, title, extract)
                if not summary:
                    continue
                url = _page_url(source, title)
                write_cache(
                    cache,
                    {"title": title, "summary": summary, "url": url, "source": "wiki"},
                )
                if add(_note(title, summary, url, "wiki")):
                    return

    # --- the web, last ----------------------------------------------------------
    for source in card.sources:
        if source.type != "web_search":
            continue
        query = " ".join(
            p
            for p in (
                card.game,
                subject.name,
                f"site:{source.site}" if source.site else "",
            )
            if p
        )
        for hit in await web_search(query, limit=2):
            summary = await summarize(card, hit["title"], hit["text"])
            if not summary:
                continue
            write_cache(
                cache,
                {
                    "title": hit["title"],
                    "summary": summary,
                    "url": hit["url"],
                    "source": "web",
                },
            )
            if add(_note(hit["title"], summary, hit["url"], "web")):
                return
        break  # one web source is enough


# ---------------------------------------------------------------------------
# The Vessel's side of a connector: its card, its subjects and its answers
# ---------------------------------------------------------------------------
def cache_root() -> Path:
    """Where the Vessel keeps what it has consulted, one folder per connector."""
    from core.app_paths import data_root

    return data_root() / "vessel_knowledge"


def card_of(connector: Any) -> WorldCard | None:
    """The world card a connector gives (``None``: it consults nothing)."""
    try:
        return WorldCard.from_dict(connector.describe_world())
    except Exception as exc:  # noqa: BLE001 - a connector without a card has no knowledge
        log_debug(f"{LOG_PREFIX} no world card: {exc}")
        return None


def subjects_from_query(query: Any, kind: str = "") -> list[Subject]:
    """The subjects a model named: one per line or comma. Splitting only; nothing is interpreted."""
    out: list[Subject] = []
    for part in re.split(r"[\n,;]+", str(query or "")):
        name = part.strip()
        if name:
            out.append(Subject(name=name[:MAX_FIELD], kind=_text(kind, 40).lower()))
    return out[:5]


async def consult_for(
    name: str,
    connector: Any,
    subjects: list[Any],
    limit: int = 3,
    *,
    cache_only: bool = False,
) -> list[dict[str, Any]]:
    """Consult the world of ``connector`` about ``subjects`` (dicts or :class:`Subject`)."""
    card = card_of(connector)
    if card is None or not card.has_sources():
        return []
    wanted = [s for s in (Subject.from_dict(x) for x in subjects) if s is not None]
    if not wanted:
        return []
    inspect = getattr(connector, "inspect", None)
    terms = getattr(connector, "subject_terms", None)
    hosts = getattr(connector, "knowledge_hosts", None)
    return await consult(
        cache_root() / slug(name),
        card,
        wanted,
        limit,
        cache_only=cache_only,
        inspect=inspect if callable(inspect) else None,
        terms=terms if callable(terms) else None,
        allowed_hosts=set(hosts) if hosts is not None else None,
    )


__all__ = [
    "KnowledgeSource",
    "Subject",
    "WorldCard",
    "card_of",
    "consult",
    "consult_for",
    "subjects_from_query",
]
