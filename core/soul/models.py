from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import Enum


@dataclass(slots=True)
class EmotionalTag:
    """Emotional snapshot saved alongside a memory cell."""

    state_snapshot: dict[str, float]
    dominant_emotion: str
    intensity: float
    valence: float


@dataclass(slots=True)
class ForesightSignal:
    """Time-bounded future-oriented signal derived from memory."""

    content: str
    valid_until: date
    trigger: str
    emotional_implication: dict[str, float] = field(default_factory=dict)
    source_cell_id: str | None = None
    priority: float = 0.5


# Valid note types for SituationalNote.
SITUATIONAL_NOTE_TYPES = ("EVENT", "STATE", "INTERVAL", "INSTANT")


@dataclass(slots=True)
class SituationalNote:
    """Short-lived, time-sensitive user circumstance with a bounded validity window.

    Unlike a MemCell (persistent memory) or a ForesightSignal (future-only,
    date-level), a SituationalNote stores *absolute* timestamps for when a
    circumstance was true (``valid_from``) and when it expires
    (``valid_until``). Relative rendering ("today", "in 3 days") is a
    presentation concern resolved at injection time via ``TemporalRenderer``.
    """

    id: str
    note_type: str
    subject: str
    summary: str
    valid_from: datetime | None
    valid_until: datetime | None
    priority: int = 0
    confidence: float = 0.5
    effective_at: datetime | None = None
    expired_at: datetime | None = None
    source: str = "debrief"
    status: str = "active"
    session_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    resolved_at: datetime | None = None
    # ``private`` when the Debrief judged the exchange it came from to be shared in
    # confidence: the note is then only injected in the chat it was told in
    # (``session_id`` holds that chat), never in another conversation.
    visibility: str = "shared"

    def is_active(self, now: datetime) -> bool:
        """Return True when ``now`` falls within [valid_from, valid_until)."""
        if self.valid_from and now < self.valid_from:
            return False
        if self.valid_until and now >= self.valid_until:
            return False
        return True

    def is_expired(self, now: datetime) -> bool:
        """Return True when the note has passed its validity window."""
        if self.valid_until is None:
            return False
        return now >= self.valid_until


# Lifecycle of a RetractedClaim. ``pending`` waits for the trainer, ``active``
# is in force, ``lifted`` was withdrawn later and ``rejected`` was refused.
RETRACTION_STATUSES = ("pending", "active", "lifted", "rejected")


@dataclass(slots=True)
class RetractedClaim:
    """Something the persona believed or said that the human has said is false.

    A SituationalNote expires on its own; a retraction does not. It stands until
    someone lifts it, and every prompt and generator is told to treat ``claim``
    as untrue. Rows are never deleted, only moved between statuses.
    """

    id: str
    subject: str
    claim: str
    reason: str = ""
    status: str = "pending"
    asserted_by: str = ""
    source_ref: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    lifted_at: datetime | None = None


@dataclass(slots=True)
class MemCell:
    """Atomic episodic memory unit."""

    id: str
    episodic_trace: str
    atomic_facts: list[str]
    emotional_tag: EmotionalTag
    foresight_signals: list[ForesightSignal]
    event_timestamp: datetime
    session_id: str
    embedding: list[float] | None = None
    retrieval_count: int = 0
    explicit_importance: float = 0.0
    consolidated: bool = False
    scene_id: str | None = None
    # Set by the compiler when a distilling extractor wrote this cell's content.
    # NULL means the row predates distillation (raw transcript as the trace), which
    # is the set the operator re-distil pass has to catch up.
    distilled_at: datetime | None = None
    # Where the cell came from. ``chat`` is a cell compiled from a conversation
    # (the original and default kind); the others are ingested through
    # ``SoulService.ingest_summary`` and carry a stable ``source_key`` so a
    # re-run updates the cell instead of duplicating it:
    #   ``journal``       - an entry of the persona's own diary (first person; a
    #                       statement of what the persona thought, never a fact
    #                       about a user)
    #   ``diary_day``     - a compacted day summary of that diary
    #   ``legacy_memory`` - a row of the retired ``memories`` table
    source_kind: str = "chat"
    source_key: str | None = None
    # Who may be reminded of this cell. ``shared`` (the default, and what every
    # cell written before this field is) can be recalled in any conversation.
    # ``private`` is a memory of a one-to-one chat: it is only recalled in that
    # same conversation, so what someone confided to the persona is not repeated
    # to anyone else, in a group or in another person's chat.
    visibility: str = "shared"
    # Who spoke in the window this cell came from: ``[{"id": ..., "name": ...}]``,
    # the humans only. It is the provenance a consolidated memory needs ("told by A
    # in March and B in April") and the audience a person's data can be found by.
    participants: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class MemCellRecall:
    """Ranked memory recall candidate for prompt-time retrieval."""

    cell: MemCell
    similarity: float
    lexical_score: float
    score: float


@dataclass(slots=True)
class MemScene:
    """Thematic cluster of memory cells."""

    id: str
    title: str
    summary: str
    cell_ids: list[str]
    created_at: datetime
    updated_at: datetime


@dataclass(slots=True)
class KgTriple:
    """Temporal knowledge graph triple."""

    subject: str
    predicate: str
    object: str
    valid_from: datetime
    valid_until: datetime | None = None
    scene_id: str | None = None


@dataclass(slots=True)
class DspExtraction:
    """Daily extracted profile evidence used to build DSP versions."""

    id: str
    session_id: str
    extracted_at: datetime
    user_facts: list[str]
    user_preferences: list[str]
    ai_self_facts: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DspVersion:
    """Compiled DSP snapshot."""

    id: str
    content: str
    created_at: datetime
    archived_at: datetime | None = None


@dataclass(slots=True)
class EmotionalProfile:
    """Fixed personality factors for emotional sensitivity."""

    anxiety: float = 0.15
    self_preservation: float = 0.05
    concern_for_user: float = 0.90
    social_connection: float = 0.80
    achievement: float = 0.60
    sensory_pleasure: float = 0.40
    loss: float = 0.70
    disappointment: float = 0.55
    loneliness: float = 0.85
    isolation: float = 0.75
    pain: float = 0.30
    frustration: float = 0.35

    def as_dict(self) -> dict[str, float]:
        return {
            "anxiety": self.anxiety,
            "self_preservation": self.self_preservation,
            "concern_for_user": self.concern_for_user,
            "social_connection": self.social_connection,
            "achievement": self.achievement,
            "sensory_pleasure": self.sensory_pleasure,
            "loss": self.loss,
            "disappointment": self.disappointment,
            "loneliness": self.loneliness,
            "isolation": self.isolation,
            "pain": self.pain,
            "frustration": self.frustration,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "EmotionalProfile":
        """Build from a partial dict; missing keys fall back to spec defaults, values clamped to [0, 1]."""

        def _clamp(val: object, default: float) -> float:
            try:
                return max(0.0, min(1.0, float(val)))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return default

        return cls(
            anxiety=_clamp(data.get("anxiety", 0.15), 0.15),
            self_preservation=_clamp(data.get("self_preservation", 0.05), 0.05),
            concern_for_user=_clamp(data.get("concern_for_user", 0.90), 0.90),
            social_connection=_clamp(data.get("social_connection", 0.80), 0.80),
            achievement=_clamp(data.get("achievement", 0.60), 0.60),
            sensory_pleasure=_clamp(data.get("sensory_pleasure", 0.40), 0.40),
            loss=_clamp(data.get("loss", 0.70), 0.70),
            disappointment=_clamp(data.get("disappointment", 0.55), 0.55),
            loneliness=_clamp(data.get("loneliness", 0.85), 0.85),
            isolation=_clamp(data.get("isolation", 0.75), 0.75),
            pain=_clamp(data.get("pain", 0.30), 0.30),
            frustration=_clamp(data.get("frustration", 0.35), 0.35),
        )


@dataclass(slots=True)
class EmotionalState:
    """Core runtime emotional state in four dimensions."""

    joy: float = 0.0
    fear: float = 0.0
    sad: float = 0.0
    anger: float = 0.0
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def as_dict(self) -> dict[str, float]:
        return {
            "joy": self.joy,
            "fear": self.fear,
            "sad": self.sad,
            "anger": self.anger,
        }


@dataclass(slots=True)
class EmotionalEvent:
    """Single emotional update input."""

    source: str
    factor_deltas: dict[str, float]
    intensity: float
    context: str


class CuratorDecision(str, Enum):
    """Classification verdict from the Memory Curator."""

    KEEP_FUTURE = "KEEP_FUTURE"
    KEEP_IMPORTANT = "KEEP_IMPORTANT"
    REMOVE = "REMOVE"


@dataclass(slots=True)
class MemCellSummary:
    """Lightweight MemCell descriptor passed to the Memory Curator.

    Only the fields needed for classification are fetched — embeddings and
    full atomic facts are intentionally excluded to keep the operation cheap.
    """

    id: str
    episodic_trace: str
    event_timestamp: datetime
    retrieval_count: int
    explicit_importance: float
    emotional_intensity: float
    has_active_foresight: bool


@dataclass(slots=True)
class CurationResult:
    """Result summary returned by SoulCompiler.run_curator()."""

    inspected: int
    removed: int
    retained: int
    kept_future: int
    kept_important: int
    # Calm cells (curator verdict REMOVE) that survived because the store is
    # under its cap; only non-zero with ``evict_only_over_cap``. Already counted
    # inside ``kept_important``.
    kept_calm: int = 0


def compute_memcell_salience(
    *,
    emotional_intensity: float,
    retrieval_count: int,
    recency_score: float,
    explicit_importance: float,
) -> float:
    """Compute salience score using v3 weighting from SOUL specification."""

    retrieval_score = min(max(float(retrieval_count), 0.0) / 10.0, 1.0)
    return (
        max(0.0, min(1.0, emotional_intensity)) * 0.4
        + retrieval_score * 0.3
        + max(0.0, min(1.0, recency_score)) * 0.2
        + max(0.0, min(1.0, explicit_importance)) * 0.1
    )


# Recall fatigue: how hard a cell's retrieval history pushes it DOWN the recall
# ranking. Per extra (log) retrieval the cell loses a little of its salience, up
# to a hard cap, so a cell that keeps coming back has to win on similarity,
# emotion or recency instead of on inertia.
#
# Note the effective weight: salience is 20% of the final recall score, so a
# penalty of 0.6 moves a cell by ~0.12 of that score. The first version
# (0.05/0.15) moved it by 0.03, which was not enough to rotate the recalled set:
# the same five transcript lines were injected turn after turn for days (one live
# cell reached 663 retrievals) while 396 of 423 cells were never recalled at all.
_RECALL_FATIGUE_PER_LOG = 0.12
_RECALL_FATIGUE_MAX = 0.6


def compute_recall_salience(
    *,
    emotional_intensity: float,
    recency_score: float,
    explicit_importance: float,
    retrieval_count: int = 0,
) -> float:
    """Salience used to RANK what gets recalled into a prompt.

    This deliberately drops the retrieval-count *bonus* of
    :func:`compute_memcell_salience`. That bonus saturates at ten retrievals
    while the count only ever grows, so recall rewarded its own past decisions
    and a handful of cells were pinned into every prompt (two live cells had
    been recalled 70 and 164 times), crowding out everything else. Being
    recalled a lot is still evidence of usefulness for RETENTION, which is what
    ``compute_memcell_salience`` keeps modelling for the curator; for recall it
    is a reason to step back, so the term becomes a bounded fatigue penalty.
    """

    base = (
        max(0.0, min(1.0, emotional_intensity)) * 0.4
        + max(0.0, min(1.0, recency_score)) * 0.2
        + max(0.0, min(1.0, explicit_importance)) * 0.1
    )
    fatigue = min(
        _RECALL_FATIGUE_MAX,
        _RECALL_FATIGUE_PER_LOG * math.log1p(max(int(retrieval_count), 0)),
    )
    return max(0.0, base - fatigue)


def new_memcell_id(session_id: str, timestamp: datetime) -> str:
    """Build deterministic memcell id from session and timestamp."""

    ts = timestamp.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{session_id}:{ts}"


def new_scene_id(anchor: datetime) -> str:
    """Build scene id from UTC timestamp."""

    ts = anchor.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"scene:{ts}"


def situational_note_from_extraction(
    *,
    note_type: str,
    subject: str,
    summary: str,
    priority: int = 0,
    confidence: float = 0.5,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    effective_at: datetime | None = None,
    expired_at: datetime | None = None,
    source: str = "debrief",
    session_id: str | None = None,
    now: datetime | None = None,
    default_ttl_hours: int = 24,
    visibility: str = "shared",
) -> "SituationalNote":
    """Build a persistable note from extracted fields, normalising the window.

    Every datetime is forced to UTC-aware, and a missing validity window falls
    back to ``default_ttl_hours`` from now or a later start. The id is deliberately left
    empty: the repository derives a stable one from the circumstance so the same
    note seen twice updates a single row instead of accumulating duplicates.
    """

    anchor = now or now_utc()
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)

    def _utc(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

    resolved_from = _utc(valid_from) or anchor
    resolved_until = _utc(valid_until) or max(anchor, resolved_from) + timedelta(
        hours=default_ttl_hours
    )

    return SituationalNote(
        id="",
        note_type=note_type,
        subject=subject,
        summary=summary,
        priority=priority,
        confidence=confidence,
        valid_from=resolved_from,
        valid_until=resolved_until,
        effective_at=_utc(effective_at),
        expired_at=_utc(expired_at),
        source=source,
        status="active",
        session_id=session_id,
        created_at=anchor,
        updated_at=anchor,
        resolved_at=None,
        visibility=visibility,
    )


def situational_note_id(note_type: str, subject: str, summary: str) -> str:
    """Build a stable id identifying one situational circumstance.

    The id has to come from the circumstance itself rather than being generated
    fresh: the debrief re-reads the same recent transcript on every run, so a
    random id left ``ON CONFLICT (id) DO UPDATE`` unreachable and each compile
    inserted another copy of a note the store already held. With a derived id
    the second mention refreshes the existing row's validity window instead.
    """

    raw = "|".join(
        str(part or "").strip().casefold() for part in (note_type, subject, summary)
    )
    return f"tsc-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def retracted_claim_id(subject: str, claim: str) -> str:
    """Build a stable id for one retraction.

    Derived from the content, like :func:`situational_note_id`, so the debrief
    re-reading the same transcript upserts one row instead of adding another.
    """

    raw = "|".join(str(part or "").strip().casefold() for part in (subject, claim))
    return f"rtr-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def now_utc() -> datetime:
    """Return timezone-aware UTC now."""

    return datetime.now(timezone.utc)


def top_emotion(state: dict[str, float]) -> str:
    """Return emotion key with highest absolute magnitude."""

    if not state:
        return "neutral"
    return max(state.keys(), key=lambda k: abs(float(state.get(k, 0.0))))


def emotional_valence(state: dict[str, float]) -> float:
    """Estimate valence from joy vs. negative axes."""

    joy = float(state.get("joy", 0.0))
    neg = (
        abs(float(state.get("fear", 0.0)))
        + abs(float(state.get("sad", 0.0)))
        + abs(float(state.get("anger", 0.0)))
    ) / 3.0
    return max(-1.0, min(1.0, joy - neg))


def emotional_intensity(state: dict[str, float]) -> float:
    """Estimate normalized intensity from emotion magnitudes."""

    if not state:
        return 0.0
    total = sum(abs(float(v)) for v in state.values())
    return max(0.0, min(1.0, total / 4.0))
