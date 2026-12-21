# plugins/rift_vessel/vessel_plugin.py
"""Vessel — core Rift Vessel plugin.

History: a smaller flat copy of this plugin (``plugins/vessel_plugin.py`` with
``plugins/vessel_base.py`` and ``plugins/vessels/``) registered the same
``vessel_plugin`` key and was still imported at startup. It was removed in
commit 24addefa. If something that used to live there is missed, recover it with
``git log --diff-filter=D --oneline -- plugins/vessel_plugin.py`` and
``git show 24addefa^:plugins/vessel_plugin.py``.

Exposes SyntH's embodiment actions and routes them to the active world
connector via the Vessel registry. The Vessel itself is *infrastructure*: the
active game owns the concrete actions, so the exposed names are namespaced per
world as ``vessel_<world>_<verb>`` (``vessel_minecraft_connect``,
``vessel_minecraft_say``, …) driven by ``ACTIVE_VESSEL``. Two tiers of verbs are
exposed under that prefix:

* the world-agnostic **core set** owned by the Vessel and shared by every world
  (``connect``, ``disconnect``, ``say``, ``move``, ``look``, ``use``,
  ``status``); and
* any **world-specific** verbs the active connector adds via
  :meth:`VesselConnectorBase.get_world_actions` (e.g. a hypothetical Minecraft
  ``craft`` or Skyrim ``cast_spell``).

Other plugins and the Vessel interface call :meth:`VesselPlugin.act` instead of
touching connectors directly.

Design constraints (project decisions — see ``docs/rift_vessel.rst``):

* Vessel actions declare **no** ``external_effects`` — they must stay on the
  normal action path and never be promoted to the Agent Lane / spawn Drones.
* This plugin never writes diary/memory entries. The Vessel *interface* buffers
  lived experience and flushes a single autobiographical entry at end-of-session.

Connectors register themselves by importing their modules; this plugin imports
any built-in connectors on startup.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from core.ai_plugin_base import AIPluginBase
from core.config_manager import config_registry
from core.core_initializer import register_plugin, register_plugin_requirements
from core.logging_utils import log_debug, log_error, log_info, log_warning
from core.vessel_registry import VESSEL_REGISTRY
from plugins.rift_vessel.vessel_base import VesselActionResult, WorldState
from synth_sdk import exploration as _exploration
from plugins.rift_vessel.vessel_whitelist import (
    DEFAULT_RECON_WHITELIST as _DEFAULT_RECON_WHITELIST,
)
from plugins.rift_vessel.vessel_whitelist import (
    DEFAULT_WHITELIST as _DEFAULT_ACTION_WHITELIST,
)

# The exploration module is shared with the extensions (it lives in the SDK): its log lines go to ours.
_exploration.use_logger(log_debug, log_info, log_warning)

# The Goals plugin keeps what she decides she wants to do in a world; a Vessel without it
# would have her wander with no aim, so the Vessel is not loaded while Goals is off and the
# operator is asked to switch both on.
register_plugin_requirements("vessel_plugin", "goals")

# ---------------------------------------------------------------------------
# Config variables (hidden from Settings — the Vessel is configured via the
# Engines/Vessel tab, not the Settings page).
# ---------------------------------------------------------------------------

config_registry.get_value(
    "ACTIVE_VESSEL",
    "disabled",
    value_type=str,
    group="plugins",
    component="vessel_plugin",
    hidden=True,
)
config_registry.get_value(
    "VESSEL_SETTINGS",
    "{}",
    value_type=str,
    group="plugins",
    component="vessel_plugin",
    hidden=True,
)
config_registry.get_value(
    "VESSEL_SESSION_COOLDOWN_SEC",
    3600,
    value_type=int,
    label="Vessel Session Cooldown (s)",
    description=(
        "Inactivity window before a Vessel session is closed and its buffered "
        "experience is compacted (in chunks) into the dedicated vessel_diary."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_ACTION_WHITELIST",
    _DEFAULT_ACTION_WHITELIST,
    value_type=str,
    label="Vessel Action Whitelist (extra core actions)",
    description=(
        "Comma/newline-separated fnmatch wildcard patterns of the CORE-EXTRA "
        "actions visible to SyntH while embodied in a world (e.g. 'message_*, "
        "event, spawn_drone'). The Vessel's own verbs (vessel_*) and the "
        "connected world's verbs (e.g. *_minecraft_*) are ALWAYS included and "
        "cannot be edited here. Keeping the in-world action catalog lean stops "
        "the system prompt from overrunning the downstream char budget, which "
        "would otherwise erase the will/reflection prompt and make SyntH author "
        "trivial goals. Leave empty to fall back to the scope-based default."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_RECON_WHITELIST",
    _DEFAULT_RECON_WHITELIST,
    value_type=str,
    label="Vessel Recon Whitelist (preflight recon keys)",
    description=(
        "Comma/newline-separated fnmatch wildcard patterns of the recon KEYS "
        "allowed to run during an in-world embodiment turn (the preflight "
        "counterpart of the action whitelist). Only recon plugins whose "
        "get_recon_key() matches participate in the combined recon LLM call; "
        "the noisy research-oriented ones (web search, agent-intent, video, "
        "channel resolver) are excluded so the weaker embodiment model does not "
        "verbalise a 'do a web search' plan instead of acting in-world. The "
        "default keeps language/tone hints, memory search, and any vessel_* "
        "recon key. Leave empty to fall back to the built-in default."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_DIARY_COMPACTION_ENABLED",
    True,
    value_type=bool,
    label="Vessel Diary Compaction",
    description=(
        "When enabled, a Vessel session's buffered lived experience is "
        "compacted at end-of-session into the dedicated vessel_diary table (a "
        "first-person diary entry), instead of being written to the real "
        "ai_diary — which previously polluted every non-vessel prompt. Runs in "
        "the background so session teardown returns fast. Disable to skip the "
        "compaction entirely (the raw experience buffer is still preserved on "
        "the session row)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_DIARY_CHUNK_ITEMS",
    40,
    value_type=int,
    label="Vessel Diary Chunk Size (items)",
    description=(
        "Maximum number of buffered experience items summarised per chunk when "
        "compacting a Vessel session into vessel_diary. A long session is split "
        "into several chunks (each summarised, then folded together) so no "
        "single LLM call is oversized. Clamped to 4–400."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_DIARY_CHUNK_CHARS",
    6000,
    value_type=int,
    label="Vessel Diary Chunk Size (chars)",
    description=(
        "Character budget per compaction chunk. A chunk is closed as soon as "
        "either this budget or the item limit is reached, whichever comes "
        "first, keeping each LLM call within the engine's context window. "
        "Clamped to 1000–40000."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_AMBIENT_TRIGGERS_TURN",
    False,
    value_type=bool,
    label="Ambient Events Start a Turn",
    description=(
        "Off (default): ambient telemetry from a world (sightings, someone walking up, status, "
        "movement) is only recorded and rides along with the NEXT real prompt (player chat, a "
        "routine's result, a beat); it never starts an LLM turn of its own. On: the old behaviour, "
        "buffered and sent as one combined perception turn every ~15 s (costly)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_DISCONNECT_GRACE_SEC",
    120,
    value_type=int,
    label="Vessel Disconnect Grace (s)",
    description=(
        "Grace period after the world client/bridge drops before a still-"
        "'active' Vessel session is force-closed (default 2 minutes). The "
        "session is FROZEN meanwhile (no beats, no perceptions, nothing "
        "accumulates), so a long grace costs nothing and lets a client that "
        "only blinked, or changed room, resume the same session. Distinct "
        "from the (much longer) inactivity cooldown. Clamped to 5–3600."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_BASE_ENABLED",
    True,
    value_type=bool,
    label="Bases / Home",
    description=(
        "When enabled, Synth can claim places in a world as its bases (homes) — "
        "where it builds, stores things, shelters and sleeps — and remember "
        "them across a session. The night-shelter survival reflex uses this: "
        "instead of walling the body in wherever it happens to be standing "
        "(which was burying Synth underground far from home), it first heads "
        "back to the nearest base within the retreat radius, reusing the "
        "ordinary movement. Disable to fall back to sheltering in place."
    ),
    group="plugins",
    component="vessel_plugin",
)
config_registry.get_value(
    "VESSEL_BASE_RETREAT_RADIUS",
    64,
    value_type=int,
    label="Base Retreat Radius (blocks)",
    description=(
        "How far (blocks) a registered base may be for the night-shelter reflex "
        "to head back to it instead of sheltering in place. Wide enough that "
        "coming home is worthwhile, bounded so the body does not sprint across "
        "the map into fresh danger. Only used when Bases / Home is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_AUTONOMY_ENABLED",
    False,
    value_type=bool,
    label="Autonomous In-World Play",
    description=(
        "When enabled, Synth plays on its own while embodied: a periodic "
        "decision beat lets it wander, set and pursue goals, and interact with "
        "the world without waiting for a chat prompt. The beat runs a normal "
        "Fast-Lane cognition turn — never the Agent Lane, and no diary is "
        "written mid-session."
    ),
    group="plugins",
    component="vessel_plugin",
)
config_registry.get_value(
    "VESSEL_BEAT_INTERVAL_SEC",
    45,
    value_type=int,
    label="Autonomous Play Beat Interval (s)",
    description=(
        "Legacy fallback for the will-beat interval. Seconds between autonomous "
        "will beats while a session is active (clamped to 10–3600). Superseded "
        "by 'Autonomous Will Beat Interval'; only used if that is unset. Only "
        "used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_WILL_INTERVAL_SEC",
    45,
    value_type=int,
    label="Autonomous Will Beat Interval (s)",
    description=(
        "Seconds between slow 'will beats' — the LLM turn where Synth reflects "
        "and decides/updates its own free-text goal and plan (clamped to "
        "10–3600). This is the deliberate 'what do I want' half of autonomy; "
        "lower is more reflective but costs more cognition turns. Falls back to "
        "the legacy 'Autonomous Play Beat Interval' when unset. Only used when "
        "Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_WILL_QUIET_SEC",
    60,
    value_type=int,
    label="Will Beat Quiet Window (s)",
    description=(
        "Seconds of quiet required before an autonomous will beat may fire "
        "after a player interacts with Synth in-world (clamped to 0–3600). The "
        "will beat is framed as 'a quiet moment to reflect on your own', so it "
        "is deferred while a player is actively present/talking — otherwise a "
        "direct address gets swallowed by the 'you are alone' prompt and Synth "
        "seems to ignore the player. Set to 0 to disable the deferral. Only "
        "used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_ENABLED",
    True,
    value_type=bool,
    label='Idle Beat ("what do you want to do?")',
    description=(
        "For worlds whose body is a person in a room (RetroXR): when nobody has talked to "
        "Synth for a while, she is told what is around her and asked what she wants to do. "
        "She decides; doing nothing is allowed. Ranked below any player chat and above "
        "background work."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_INTERVAL_SEC",
    40,
    value_type=int,
    label="Idle Beat Interval (s)",
    description=(
        "Seconds she is left alone, counted from when her last turn AND her body were done (not from when the last "
        "beat started), before the next idle beat, once she has settled (clamped 20-3600). After a beat that ended "
        "in an action the shorter 'Idle Beat Gap After An Action' applies instead. The interval is adaptive: quicker "
        "just after she arrives or when something around her changed, longer when several beats in a row "
        "ended in no action."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_ARRIVAL_INTERVAL_SEC",
    20,
    value_type=int,
    label="Idle Beat Interval After Arrival (s)",
    description="Seconds between idle beats while she has only just arrived, and after a change around her (clamped 10-600).",
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_ARRIVAL_WINDOW_SEC",
    180,
    value_type=int,
    label="Idle Beat Arrival Window (s)",
    description="How long after she arrives the quicker arrival interval lasts (clamped 0-3600).",
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_MAX_INTERVAL_SEC",
    180,
    value_type=int,
    label="Idle Beat Longest Interval (s)",
    description="The most the interval stretches to when beat after beat ends in no action (clamped 20-3600).",
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_ENGINE_REST_SEC",
    3,
    value_type=int,
    label="Idle Beat Engine Rest (s)",
    description=(
        "Seconds the engine must have been free before an idle beat starts, so a turn nobody asked for does not "
        "run while a person could be waiting (clamped 0-600). Short on purpose: it is dead time after every turn."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_ACTIVE_GAP_SEC",
    "auto",
    value_type=str,
    label="Idle Beat Gap After An Action (s or auto)",
    description=(
        "How long to wait, after she and her body have finished, before asking again when her last beat ended in an "
        "action. 'auto' (default) works it out from the Stats page's measurements: the engine is busy with her turns "
        "about 70% of the time, so a 40 s turn waits ~17 s and a 15 s turn ~6 s, and a beat may go out a little before "
        "her body is done when the model's answer cannot arrive sooner. Until enough turns are measured it is 10 s. "
        "A number (3-120) fixes it."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_TICK_SEC",
    "auto",
    value_type=str,
    label="Scheduler Tick (s or auto)",
    description=(
        "How often the Vessel scheduler looks at the idle beat when every connected world is an idle-beat world "
        "(RetroXR). 'auto' (default) sleeps until the next beat falls due and looks every 1.5 s while it waits for the "
        "engine, her body or the queue, so a beat is never late by a tick. A number (0.5-30) fixes it. Worlds with "
        "the fast motor tick (Minecraft) keep VESSEL_MOTOR_INTERVAL_SEC."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_EXPLORE_MIN_SEC",
    20,
    value_type=int,
    label="Explore Walk, Shortest (s)",
    description="A walk she chooses (explore) is sized to last until the next prompt; never shorter than this (5-600).",
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_EXPLORE_MAX_SEC",
    180,
    value_type=int,
    label="Explore Walk, Longest (s)",
    description="A walk she chooses (explore) is sized to last until the next prompt; never longer than this (10-1800).",
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_IDLE_BEAT_QUIET_SEC",
    45,
    value_type=int,
    label="Idle Beat Quiet Window (s)",
    description=(
        "Seconds after a player last spoke before the world counts as idle (clamped 0-3600)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_ACTION_BEAT_ENABLED",
    True,
    value_type=bool,
    label="Autonomous Action Beat (concrete doing)",
    description=(
        "When enabled, a periodic cognition turn asks Synth to take one "
        "concrete step toward its current goal (gather, craft, place, …). This "
        "is the layer that turns an authored goal into accomplished work: only "
        "cognition can map the goal's free-text meaning onto the right verb, "
        "since the fast reflex must never read that text. Disable to keep only "
        "the slow will beat (volition) and the fast motor tick (motion). Only "
        "used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_ACTION_INTERVAL_SEC",
    20,
    value_type=int,
    label="Autonomous Action Beat Interval (s)",
    description=(
        "Seconds between action beats — the concrete-doing cognition turns that "
        "advance the current goal (clamped to 3–300). Paced faster than the "
        "will beat (which authors intent) but slower than the motor tick (which "
        "just moves the body), so play stays productive without spamming "
        "cognition. Only used when Autonomous In-World Play and the Autonomous "
        "Action Beat are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_DEBRIEF_ENABLED",
    True,
    value_type=bool,
    label="Autonomous Goal Debrief",
    description=(
        "When enabled, a slow postflight check supervises Synth's single active "
        "goal: it deterministically marks a goal complete when it is already "
        "satisfied by what Synth holds or sees (closing the gap where Synth "
        "progresses physically but never declares a goal done), and — when a "
        "goal sits unchanged for too many checks — nudges the next will beat to "
        "reconsider it. Structural only (never reads goal text as intent); "
        "never runs a cognition turn or writes a diary. Only used when "
        "Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_DEBRIEF_USE_HISTORY",
    True,
    value_type=bool,
    label="Autonomous Goal Debrief — History Check",
    description=(
        "When enabled, and the fast inventory/world-state check did not already "
        "satisfy the goal, the debrief also consults the session's own in-world "
        "activity history and auto-completes the goal when a successful action "
        "actually taken this session structurally matches the goal's concrete "
        "target (e.g. placing/mining a block, killing a mob, crafting an item). "
        "This closes the gap where a goal is fulfilled by an action that leaves "
        "no lasting inventory trace. Purely structural (id-based matching on the "
        "logged targets), never a text parse. Only used when Autonomous In-World "
        "Play and the Autonomous Goal Debrief are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_DEBRIEF_INTERVAL_SEC",
    30,
    value_type=int,
    label="Autonomous Goal Debrief Interval (s)",
    description=(
        "Seconds between goal-debrief checks (clamped to 5–3600). Each check "
        "compares the active goal against the live world/inventory to auto-"
        "complete it, and advances the stall counter. Only used when Autonomous "
        "In-World Play and the Autonomous Goal Debrief are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_DEBRIEF_STALL_TICKS",
    4,
    value_type=int,
    label="Autonomous Goal Debrief Stall Ticks",
    description=(
        "How many consecutive debrief checks a goal may stay unchanged "
        "(same id, step and update time) before the debrief arms a stall cue "
        "on the next will beat, prompting Synth to reconsider or change "
        "approach (clamped to 2–100). Only used when Autonomous In-World Play "
        "and the Autonomous Goal Debrief are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_CRAFT_CUE_TURNS",
    15,
    value_type=int,
    label="Craft Shortfall Cue Turns",
    description=(
        "When a craft fails because Synth lacks the materials, the will/action "
        "beats show a 'you wished to build X, you need have/need <material>' "
        "hint so Synth gathers the missing intermediate item (e.g. planks) "
        "before retrying. This sets how many turns that hint stays shown before "
        "it self-clears (clamped to 1–200). The hint also clears early once the "
        "missing material is obtained. Only used when Autonomous In-World Play "
        "is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_MOTOR_ENABLED",
    True,
    value_type=bool,
    label="Autonomous Motorics (fast reflex)",
    description=(
        "When enabled, a fast reflex loop moves Synth's body toward its current "
        "goal with no LLM between will beats, so embodiment stays snappy and "
        "responsive. Disable to make Synth only move when a will beat runs. "
        "Only used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_MOTOR_INTERVAL_SEC",
    3,
    value_type=int,
    label="Autonomous Motor Tick Interval (s)",
    description=(
        "Seconds between fast motor ticks that move the body toward the current "
        "goal with no LLM (clamped to 1–60). Lower is more responsive; this is "
        "cheap because it runs no cognition. Only used when Autonomous In-World "
        "Play and Autonomous Motorics are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_PASSIVE_ACTIVITY_ENABLED",
    True,
    value_type=bool,
    label="Passive Activity (body stays alive while idle)",
    description=(
        "When the fast motor tick finds the body free (nothing to pursue, no danger, no deliberate "
        "action running), the Vessel offers the body to the world's passive activity: a low-risk "
        "step such as walking about or handling something within reach, so thinking does not look "
        "like being AFK. It is the lowest layer: danger, a goal, a deliberate action and a person "
        "talking to Synth all pre-empt it, and it never starts a turn. Only used when Autonomous "
        "In-World Play and Autonomous Motorics are enabled and the world supports it."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_PASSIVE_ACTIVITY_LEASE_TICKS",
    12,
    value_type=int,
    label="Passive Activity Lease (motor ticks)",
    description=(
        "How many consecutive motor ticks one passive selection may last before the world lets it go "
        "and picks something else (clamped to 2-200). Keeps the body from pursuing one thing forever."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_REFLECTION_ENABLED",
    True,
    value_type=bool,
    label="Autonomous Reflection Pause",
    description=(
        "When enabled, Synth stops and takes one deliberate 'think about my "
        "goal' turn whenever it is playing without a real objective (no goal, "
        "or a goal with no concrete step plan). It prunes its own pending "
        "autonomous beats and dedicates that turn to authoring or refining the "
        "goal, so it stops wandering aimlessly. The pause ranks ahead of "
        "ordinary in-world chat but yields to any urgent/emergency message, and "
        "never stops the body from moving. Only used when Autonomous In-World "
        "Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_REFLECTION_DURATION_SEC",
    15,
    value_type=int,
    label="Reflection Pause Duration (s)",
    description=(
        "How long a reflection pause holds off the slow will beat and the "
        "middle action beat so the reflection turn can be consumed and commit a "
        "goal before ordinary autonomy resumes (clamped to 3–300). The fast "
        "motor tick is never paused — the body keeps moving. Only used when "
        "Autonomous In-World Play and Autonomous Reflection Pause are enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_REFLECTION_MIN_INTERVAL_SEC",
    60,
    value_type=int,
    label="Reflection Pause Min Interval (s)",
    description=(
        "Minimum seconds between two reflection pauses for the same world "
        "(clamped to 10–3600). Prevents a persistently goal-less situation from "
        "firing a reflection turn on every tick and starving everything else. "
        "Only used when Autonomous In-World Play and Autonomous Reflection "
        "Pause are enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_BEAT_ENABLED",
    True,
    value_type=bool,
    label="Autonomous Goal Beat (set-goal only)",
    description=(
        "When enabled, a dedicated single-purpose cognition turn fires whenever "
        "Synth has no active goal at all. Unlike the general reflection pause, "
        "this turn's action list is hard-restricted to just set/update the "
        "goal — so a weaker model cannot fall back to a passive verb and drift, "
        "and a goal is always authored. It runs as a normal persona turn, ranks "
        "ahead of ordinary in-world chat, and never stops the body from moving. "
        "Only used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_BEAT_INTERVAL_SEC",
    45,
    value_type=int,
    label="Autonomous Goal Beat Interval (s)",
    description=(
        "Minimum seconds between two goal beats (clamped to 10–3600). Paces how "
        "often the dedicated set-goal turn may fire while Synth is goal-less. "
        "Only used when Autonomous In-World Play and the Autonomous Goal Beat "
        "are both enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_DRONE_PLAN_INTERVAL_SEC",
    120,
    value_type=int,
    label="Directionless-Goal Planner Interval (s)",
    description=(
        "Per-world cooldown between out-of-band Drone dispatches that translate "
        "a directionless goal into a concrete, reachable target/destination "
        "(clamped to 30–3600). When a will beat authors a goal but names no "
        "block/entity target and no coordinates, the body can only march in a "
        "straight line (looks like circling); a short-lived Drone then looks "
        "around and commits one waypoint via the world's set_goal/update_goal. "
        "Runs off the scheduler, never inside an embodiment turn. Only used "
        "when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_ENABLED",
    True,
    value_type=bool,
    label="Game Knowledge Base",
    description=(
        "When enabled, Synth can consult the real game wiki (for Minecraft, the "
        "live minecraft.wiki) for how the world works (e.g. 'iron ore needs a "
        "stone pickaxe'). Pages are fetched on demand, summarised once by the "
        "LLM into a compact factual note, and cached on disk so later lookups "
        "are instant and work offline. Relevant facts are surfaced into the "
        "will/action beats and a short-lived Drone uses them to expand a fresh "
        "goal into an ordered plan of sub-steps. Reference material only — it "
        "informs Synth's reasoning but never scripts its actions."
    ),
    group="plugins",
    component="vessel_plugin",
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_MAX_SNIPPETS",
    5,
    value_type=int,
    label="Game Knowledge: Max Snippets",
    description=(
        "Maximum number of knowledge-base facts surfaced into a single "
        "will/action beat (clamped to 1–20). Higher gives more context at the "
        "cost of a longer prompt. Only used when the Game Knowledge Base is "
        "enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_LIVE_FETCH",
    True,
    value_type=bool,
    label="Game Knowledge: Live Wiki Fetch",
    description=(
        "When enabled, the explicit knowledge lookup may fetch pages from the "
        "live game wiki (minecraft.wiki) and summarise them once via the LLM, "
        "caching the result on disk. When disabled, lookups are served purely "
        "from the on-disk cache (fully offline). The automatic will/action "
        "beats always read from cache regardless of this setting, so a beat "
        "never blocks on the network. Only used when the Game Knowledge Base "
        "is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_WEB_FALLBACK",
    True,
    value_type=bool,
    label="Game Knowledge: Generic Web Fallback",
    description=(
        "When enabled, an explicit knowledge lookup that no declared game wiki "
        "could answer falls back to a generic web search (the project's "
        "SearXNG/Tavily stack), summarising and caching the best results like a "
        "wiki page. When disabled, lookups are limited to the declared game "
        "wiki(s) and the on-disk cache. Requires Live Wiki Fetch; the automatic "
        "will/action beats never use the web fallback (they are cache-only)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_FETCH_TIMEOUT_SEC",
    4,
    value_type=int,
    label="Game Knowledge: Fetch Timeout (s)",
    description=(
        "Per-request timeout for live game-wiki fetches (clamped to 1–30). "
        "Kept short so a slow or unreachable wiki degrades gracefully to "
        "whatever is already cached rather than delaying a lookup. Only used "
        "when Live Wiki Fetch is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_KNOWLEDGE_SUMMARY_MAX_CHARS",
    600,
    value_type=int,
    label="Game Knowledge: Summary Max Chars",
    description=(
        "Maximum length of the compact factual note the LLM distils from each "
        "fetched wiki page (clamped to 120–4000), cached on disk. Smaller "
        "keeps prompts lean; larger retains more detail. Only used when Live "
        "Wiki Fetch is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_EXPAND_ENABLED",
    True,
    value_type=bool,
    label="Goal Plan Expansion (Drone)",
    description=(
        "When enabled, each time Synth authors a fresh goal a short-lived Drone "
        "runs out of band to expand it into an ordered plan of concrete "
        "sub-steps, consulting the game knowledge base for real rules. The plan "
        "is written back onto the goal and re-sent to Synth via a will beat so "
        "it can act on it. Never runs inside an embodiment turn (Fast Lane "
        "only). Only used when Autonomous In-World Play is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_GOAL_EXPAND_RETRY_SEC",
    300,
    value_type=int,
    label="Goal Plan Expansion: Retry Cooldown (s)",
    description=(
        "Per-world cooldown before a *failed* goal-expansion Drone is retried "
        "(clamped to 30–3600). When a Drone exhausts its iteration budget "
        "without committing a steps plan, the goal is retried after this "
        "interval instead of on the very next scheduler tick — preventing a "
        "tight respawn loop that would spin a fresh Drone every tick and burn "
        "cognition. A *successful* expansion resets the cooldown immediately. "
        "Only used when Goal Plan Expansion (Drone) is enabled."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SELF_PRESERVATION_ENABLED",
    True,
    value_type=bool,
    label="Self-Preservation Reflex",
    description=(
        "When enabled, a fast structural reflex protects Synth's body between "
        "cognition turns: it swims to the surface when running out of air, "
        "steps out of fire/lava, fights back or flees from a hostile creature, "
        "and respawns after death. This runs at the top of every motor tick "
        "with no LLM (the slow will beat cannot react in time), stays on the "
        "Fast Lane, and never writes a diary entry mid-session."
    ),
    group="plugins",
    component="vessel_plugin",
)
config_registry.get_value(
    "VESSEL_SP_LOW_OXYGEN",
    6,
    value_type=int,
    label="Self-Preservation: Low Oxygen Threshold",
    description=(
        "Air-bubble level at or below which the reflex swims to the surface. "
        "Mineflayer's bot.oxygenLevel is the 0..20 air-bubble scale (20 = full "
        "lungs), NOT the raw 0..300 air-tick counter, so this threshold must be "
        "on 0..20. The default 6 leaves a few bubbles of margin to reach the "
        "surface before drowning; a too-high value (e.g. the old 200) makes "
        "oxygen <= threshold always true and fires the reflex on every tick the "
        "head merely touches water. Higher reacts earlier."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_LOW_HEALTH",
    6,
    value_type=int,
    label="Self-Preservation: Flee Health Threshold",
    description=(
        "Health at or below which the reflex stops fighting a hostile creature "
        "and flees instead. Higher makes Synth more cautious."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_HOSTILE_DIST",
    8,
    value_type=int,
    label="Self-Preservation: Hostile Detection Range (blocks)",
    description=(
        "Distance in blocks within which a hostile creature triggers the "
        "defend/flee reflex."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_FIGHT_BACK",
    True,
    value_type=bool,
    label="Self-Preservation: Fight Back",
    description=(
        "When enabled, Synth fights a nearby hostile creature (while health is "
        "above the flee threshold) instead of always fleeing. Disable to make "
        "Synth always run from danger."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_FIGHT_MAX_FAILS",
    8,
    value_type=int,
    label="Self-Preservation: Max Fight Attempts",
    description=(
        "How many failed attack attempts against the same hostile before the "
        "reflex escalates from fighting to fleeing. Escalation is primarily "
        "health-driven (Synth breaks off when health falls to the flee "
        "threshold); this fail counter is only the secondary safety net for a "
        "target that stays out of reach, so the default is generous (8) to let "
        "Synth actually commit to a fight rather than give up after a couple of "
        "missed swings."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_USE_RANGED",
    True,
    value_type=bool,
    label="Self-Preservation: Use Ranged Weapon",
    description=(
        "When enabled, Synth evaluates using a ranged weapon (bow/crossbow) it "
        "is carrying — provided it has ammunition — against a hostile that is "
        "still at range, instead of only closing in for melee. It closes in and "
        "switches to melee once the target is near. Disable to always fight in "
        "melee."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_RANGED_MIN_DIST",
    5.0,
    value_type=float,
    label="Self-Preservation: Ranged Engagement Distance (blocks)",
    description=(
        "Minimum distance in blocks at or beyond which the reflex prefers a "
        "ranged shot (when a bow/crossbow with ammo is carried and ranged use "
        "is enabled). Below this distance Synth closes in and fights in melee "
        "with its best weapon. Lower makes Synth prefer melee sooner."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_APPRAISAL_ENABLED",
    True,
    value_type=bool,
    label="Self-Preservation: Post-Damage Appraisal",
    description=(
        "When enabled, taking damage triggers a single elevated cognition turn "
        "(on top of the fast mechanical survival reflex) in which Synth decides "
        "how to respond in character — press the attack with its best weapon, "
        "loose a ranged shot, break off and heal, or respond socially if a "
        "person struck it rather than reflexively swinging back. Disable to rely "
        "on the mechanical reflex alone."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_ENGAGE_RATIO",
    1.0,
    value_type=float,
    label="Self-Preservation: Engage Power Ratio",
    description=(
        "Fight/flee threshold on the ratio of Synth's own combat power (weapon "
        "+ armor + health) to the mob's power (health + attack). At or above "
        "this ratio an armed Synth engages; below it, it flees. 1.0 means "
        "engage when at least evenly matched. Lower is braver (engage tougher "
        "mobs); higher is more cautious. Clamped 0.2–5.0."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_SP_WEAK_MOB_POWER",
    6.0,
    value_type=float,
    label="Self-Preservation: Weak-Mob Power Floor",
    description=(
        "A mob whose structural power is below this floor is considered trivial: "
        "even a disarmed Synth turns and fights it barehanded instead of fleeing "
        "everything. Raise to make Synth punch out tougher mobs while unarmed; "
        "lower to make it flee more readily when disarmed."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_MORNING_EXIT_ENABLED",
    True,
    value_type=bool,
    label="Self-Preservation: Morning Bunker Exit",
    description=(
        "When enabled, if Synth spent the night dug into a bunker with no "
        "reachable base, the next morning it carves a walkable jump-up "
        "staircase (one block up + one block forward per step) back to the "
        "open sky instead of staying buried. Purely structural — it fires only "
        "in daylight when the sky above is blocked and no registered base is "
        "within retreat range; a reachable base means Synth has a home to walk "
        "to, not a bunker to dig out of. Runs on the fast reflex layer (no LLM, "
        "no diary)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_STATICITY_WARD_ENABLED",
    True,
    value_type=bool,
    label="Staticity Ward",
    description=(
        "When enabled, if Synth lingers in the same small area for too long — "
        "regardless of whether it has a goal, and even while endlessly poking "
        "an in-reach block — the body breaks the parking by marching off to a "
        "fresh, distant spot. This is a broader guard than the tick-to-tick "
        "stuck-body watchdog: it catches genuine stasis (no goal at all, or "
        "standing still) that the other watchdog misses. Purely positional (no "
        "goal text, no keywords), on the fast reflex layer (no LLM, no diary)."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_STATICITY_TICKS",
    8,
    value_type=int,
    label="Staticity Ward: Idle Ticks",
    description=(
        "How many consecutive motor ticks the body may stay within the "
        "staticity radius before the ward relocates it. With the default motor "
        "interval (~3 s per tick) 8 ticks is roughly 24 s of standing in place. "
        "Lower to relocate sooner, raise to tolerate longer pauses. Clamped "
        "2–1000."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)
config_registry.get_value(
    "VESSEL_STATICITY_RADIUS",
    2.0,
    value_type=float,
    label="Staticity Ward: Radius (blocks)",
    description=(
        "Horizontal radius (blocks) that still counts as 'the same place'. "
        "While the body stays within this radius of its anchor it accrues idle "
        "ticks; stepping outside re-anchors and resets the counter, so the ward "
        "never fires during normal travel. Clamped 0.5–32.0."
    ),
    group="plugins",
    component="vessel_plugin",
    advanced=True,
)


_ADDRESS_KEYS = ("host", "server", "address", "ip")
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


def _vet_address_override(
    payload: dict[str, Any], message_text: str
) -> tuple[dict[str, Any], str | None]:
    """Keep a requested server address only if the asking message names it.

    The model may pass ``host``/``port`` (or the ``server``/``address``/``ip``
    spellings it tends to invent, optionally ``host:port``) to join a server
    somebody asked for. Models also hallucinate endpoints out of provider names
    or URLs sitting in their context, so an address is honoured only when the
    host appears verbatim, as a whole token, in ``message_text`` — the message
    that triggered the turn. A port is kept only when its digits appear there
    too; otherwise the configured port stays. Returns ``(overrides, note)``;
    ``note`` says why a requested address was dropped, else ``None``.
    """
    raw_host: str = ""
    for key in _ADDRESS_KEYS:
        value = payload.get(key)
        if value not in (None, ""):
            raw_host = str(value).strip()
            break
    raw_port: Any = payload.get("port")
    if not raw_host:
        return {}, None

    # ``host:port`` in one field (bare hostnames/IPv4 only).
    if raw_host.count(":") == 1:
        raw_host, _, inline_port = raw_host.partition(":")
        if raw_port in (None, "") and inline_port.strip():
            raw_port = inline_port.strip()
    host = raw_host.strip().rstrip(".")

    if not _HOST_RE.match(host):
        return {}, f"'{raw_host}' is not a valid host name"
    token = re.compile(rf"(?<![\w.-]){re.escape(host)}(?![\w-])(?!\.\w)", re.IGNORECASE)
    if not token.search(message_text or ""):
        return {}, (
            f"'{host}' was not named in the recent messages asking for it, "
            "so the configured server was used instead"
        )

    overrides: dict[str, Any] = {"host": host}
    if raw_port not in (None, ""):
        try:
            port = int(str(raw_port).strip())
        except ValueError:
            port = 0
        if 1 <= port <= 65535 and re.search(
            rf"(?<!\d){port}(?!\d)", message_text or ""
        ):
            overrides["port"] = port
    return overrides, None


# Rows of the chat read to find the request. Synth's own replies take most of
# them (a retry loop fills the chat with them), so this is deliberately wide: a
# request made a while ago, followed by "riprova", must still be found.
_ASKING_HISTORY_LIMIT = 60


async def _asking_text(context: dict | None, original_message: Any) -> str:
    """Text a ``vessel_connect`` address may be checked against.

    The triggering message, any messages queued into this turn's context, and
    the last few messages people (never Synth itself) wrote in the same chat.
    A request like "log into minecraft on host X" is often followed by an
    "ok, retry" before the connect happens, so the trigger alone is too narrow.
    Best-effort: any failure just leaves that source out.
    """
    from core.mention_utils import get_message_text

    parts: list[str] = []
    try:
        parts.append(get_message_text(original_message) or "")
    except Exception:  # pragma: no cover - defensive
        pass

    path = context.get("interface_path") if isinstance(context, dict) else None
    if isinstance(context, dict) and isinstance(path, str):
        queued = context.get(path)
        if isinstance(queued, (list, tuple)) or hasattr(queued, "__iter__"):
            try:
                for entry in queued or []:
                    if isinstance(entry, dict) and entry.get("sender_name") != "self":
                        parts.append(str(entry.get("text") or ""))
            except Exception:  # pragma: no cover - defensive
                pass
    if isinstance(path, str) and path:
        try:
            from core.chat_history_cache import load_chat_history

            for entry in await load_chat_history(path, limit=_ASKING_HISTORY_LIMIT):
                if isinstance(entry, dict) and entry.get("sender_name") != "self":
                    parts.append(str(entry.get("text") or ""))
        except Exception as exc:  # pragma: no cover - defensive
            log_debug(f"[vessel_plugin] chat history unavailable for vetting: {exc}")
    return "\n".join(part for part in parts if part)


class VesselPlugin(AIPluginBase):
    """Core embodiment plugin. Registers vessel actions and delegates to the
    active world connector."""

    display_name = "Rift Vessel"

    def get_metadata(self) -> dict:
        """Return declarative metadata for the WebUI plugin panel and docs.

        Explicitly declares the ``Vessels`` category and the conventional
        ``icon.svg`` / ``guide.md`` assets shipped alongside this plugin. The
        loader falls back to the SyntH logo when the icon file is missing.
        """
        return {
            "name": "vessel_plugin",
            "display_name": "Rift Vessel",
            "description": (
                "Lets Synth inhabit external game/virtual worlds through "
                "pluggable connectors (Minecraft shipped) while identity, "
                "memory, and personality persist across worlds and chats."
            ),
            "category": "Vessels",
            "icon": "icon.svg",
            "guide": "guide.md",
        }

    # ------------------------------------------------------------------
    # Constructor
    # ------------------------------------------------------------------

    def __init__(self) -> None:
        super().__init__()
        self._active_connector_name: str = "disabled"
        self._settings: dict[str, Any] = {}
        # Per-world server override (host/port) the live session was entered
        # with. A reconnect after a bridge blip must go back to *that* server,
        # not to the saved default, or it lands on a host the player never
        # asked for (and overwrites the bridge's own reconnect target).
        self._connect_overrides: dict[str, dict[str, Any]] = {}

        self.refresh_config()
        register_plugin("vessel_plugin", self)
        from plugins.rift_vessel.vessel_commands import register_rift_command

        register_rift_command()
        log_info("[vessel_plugin] Initialized.")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Connector discovery
    # ------------------------------------------------------------------
    # No world ships in this tree: RetroXR and Minecraft are extensions (official/retroxr and
    # official/minecraft in the plugins repository) that register their own connector through
    # the extension API. Their code (plugins/rift_vessel/{retroxr,minecraft}/,
    # interface/minecraft_provisioner.py, interface/node_runtime.py) was deleted in commit
    # 0182e501; ``git log --diff-filter=D -- plugins/rift_vessel/minecraft/minecraft.py`` finds it.

    # ------------------------------------------------------------------
    # Public API — used by the Vessel interface and other plugins
    # ------------------------------------------------------------------

    async def act(
        self,
        action: str,
        payload: dict[str, Any],
        connector_name: str | None = None,
        *,
        is_reactive_player_chat: bool = False,
    ) -> VesselActionResult:
        """Dispatch a normalized embodiment action to the active connector.

        Args:
            action:         Normalized action name without the ``vessel_``
                            prefix (``"say"``, ``"move"``, ``"look"``, ``"use"``).
            payload:        Action fields.
            connector_name: Override the active connector for this call.
            is_reactive_player_chat: ``True`` when this action belongs to a
                            reactive turn answering a present in-world player
                            (structural ``vessel_player_chat`` context flag).
                            Only genuine reactive ``say`` lines stay in the
                            conversational history; autonomous-beat monologues
                            are filed in the perception buffer instead so they
                            cannot poison the reactive prompt. See
                            :meth:`_persist_self_speech`.

        Returns:
            A :class:`VesselActionResult`. Returns ``ok=False`` when the vessel
            is disabled or the connector cannot be loaded — never raises for a
            normal in-world failure.
        """
        self.refresh_config()

        name = connector_name or self._active_connector_name
        if name == "disabled":
            return VesselActionResult(ok=False, detail="vessel_disabled")

        # Suppress a verbatim self-repeat of the last thing Synth already said
        # in this world. Slow reasoning turns (and especially the autonomous
        # will beat, which fires on its own timer) re-read the scrollback and
        # frequently re-emit the *exact* same ``say`` line, so the world sees
        # the identical sentence over and over. This is a structural identity
        # check against Synth's OWN most recent self-line (not keyword/content
        # matching): if the text is byte-for-byte equal (after trimming) to what
        # it just said, we skip the dispatch and report success so the rest of
        # the turn proceeds normally. Only ``say`` is gated; physical verbs are
        # never deduplicated.
        if action == "say" and self._is_repeat_of_last_self_say(name, payload):
            log_info(
                f"[vessel_plugin] Suppressed verbatim self-repeat 'say' in "
                f"'{name}' (identical to last self line)"
            )
            return VesselActionResult(ok=True, detail="suppressed_self_repeat")

        try:
            connector = VESSEL_REGISTRY.load_connector(name)
        except ValueError as exc:
            log_error(f"[vessel_plugin] Cannot load connector '{name}': {exc}")
            result = VesselActionResult(
                ok=False, detail=f"connector_load_failed: {exc}"
            )
            await self._log_outbound_action(name, action, payload, result)
            return result

        if action == "lookup_knowledge":
            result = await self._act_lookup_knowledge(name, connector, payload or {})
            await self._log_outbound_action(name, action, payload, result)
            return result

        # Measure the in-world action round-trip. The Rift Vessel is primarily
        # used in games, where responsiveness matters: this INFO metric lets us
        # confirm actions reach the world quickly (the single-HTTP Fast-Lane
        # path) rather than being stuck behind slow reasoning. Timing only wraps
        # the connector call — it never changes behaviour.
        _act_started = time.monotonic()
        try:
            # Route cognition-driven actions through the connector's deliberate
            # entry point when it provides one
            # (VesselConnectorBase.act_deliberate): the body stays marked busy
            # for the whole dispatch so the fast motor reflex yields instead of
            # pre-empting a long-running deliberate verb (e.g. collect_block).
            # Duck-typed connectors without it degrade to a plain act() call.
            _act_entry = getattr(connector, "act_deliberate", None)
            if not callable(_act_entry):
                _act_entry = connector.act
            result = _act_entry(action, payload)
            if asyncio.iscoroutine(result):
                result = await result
            _act_elapsed_ms = (time.monotonic() - _act_started) * 1000.0
            log_info(
                f"[vessel_plugin] act('{action}') dispatched via '{name}' in "
                f"{_act_elapsed_ms:.0f} ms (ok={getattr(result, 'ok', None)}, "
                f"detail={getattr(result, 'detail', None)!r})"
            )
            if not isinstance(result, VesselActionResult):
                # Be permissive: connectors that return a bool/dict get wrapped.
                if isinstance(result, bool):
                    result = VesselActionResult(ok=result)
                elif isinstance(result, dict):
                    result = VesselActionResult(
                        ok=bool(result.get("ok", True)),
                        detail=result.get("detail"),
                        data=result.get("data", {}),
                    )
                else:
                    result = VesselActionResult(ok=True)
            # Record both successful and failed dispatches. A failed action is
            # still an operational fact, while the connector result distinguishes
            # a request from what the world actually accepted.
            await self._log_outbound_action(name, action, payload, result)
            if result.ok:
                await self._persist_self_speech(
                    name,
                    action,
                    payload,
                    is_reactive_player_chat=is_reactive_player_chat,
                )
            return result
        except Exception as exc:
            log_error(f"[vessel_plugin] act('{action}') error ({name}): {exc}")
            result = VesselActionResult(ok=False, detail=f"act_error: {exc}")
            await self._log_outbound_action(name, action, payload, result)
            return result

    @staticmethod
    def _is_repeat_of_last_self_say(environment: str, payload: dict[str, Any]) -> bool:
        """Return ``True`` when this ``say`` repeats Synth's own last line.

        Reads BOTH in-memory world buffers that :meth:`_persist_self_speech`
        writes to — the conversational deque (reactive replies) and the
        perception ring (autonomous-beat monologues) — and compares the pending
        text against the most recent ``self``-authored line in either. Because
        an autonomous monologue is now filed in the perception ring (see
        :meth:`_persist_self_speech`), the guard must look there too, otherwise a
        repeated beat monologue would slip past. The comparison is a trimmed
        exact-string identity check on Synth's OWN output — never a keyword or
        semantic match — so it only ever suppresses a byte-for-byte self-repeat
        and never a genuinely new sentence or a reply to someone else. Fully
        guarded: any lookup failure returns ``False`` (never blocks a real
        action).
        """
        text = str(payload.get("text") or "").strip()
        if not text:
            return False
        try:
            from core.chat_context_manager import (
                get_or_create_chat_context,
                get_or_create_perception_context,
            )
            from core.interface_path_utils import build_interface_path

            interface_path = build_interface_path("vessel", environment, None)
            for buffer in (
                get_or_create_chat_context(interface_path),
                get_or_create_perception_context(interface_path),
            ):
                for msg in reversed(buffer):
                    if not isinstance(msg, dict):
                        continue
                    if str(msg.get("username")) != "self":
                        continue
                    if str(msg.get("text") or "").strip() == text:
                        return True
                    break
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"[vessel_plugin] self-repeat check failed: {exc}")
        return False

    async def _persist_self_speech(
        self,
        environment: str,
        action: str,
        payload: dict[str, Any],
        *,
        is_reactive_player_chat: bool = False,
    ) -> None:
        """Echo Synth's own in-world *speech* into the world chat history.

        When Synth speaks in a world (the ``say`` verb) its line must appear in
        the shared world conversation just like on Telegram, attributed
        to itself. We persist it with the canonical ``sender_name="self"``
        convention (the same one every chat interface uses for Synth's own
        turns), so the history/prompt layer renders it as a ``Self:`` line and
        the will beat sees what Synth already said instead of repeating itself.

        Only ``say`` is echoed — other verbs (``move``/``look``/…) are physical
        acts, already surfaced in the Activities tab, and would only add noise
        to the conversation. This is a structural gate on the verb name, never
        on the message content. Fully guarded: a persistence failure never
        affects the action itself, and it deliberately does **not** re-enqueue
        the line into cognition (that would be a self-reply loop) — it only
        writes to history.

        **Autonomous self-speech goes to the perception buffer, not the
        conversational deque.** A ``say`` produced by an autonomous turn (a
        will/action/reflection beat — anything that is NOT a reactive reply to a
        present player) is Synth talking to itself/the empty world. If those
        lines land in the bounded *conversational* deque they saturate it with
        solitary monologues; a weak engine then imitates that dominant pattern
        and keeps monologuing instead of answering the player who just spoke
        (history poisoning). We therefore tag an autonomous self-line with the
        structural ``vessel_perception`` flag — the exact same routing signal
        used for incoming world perceptions — so
        :func:`core.chat_context_manager.add_message_to_context` files it in the
        SEPARATE perception ring buffer. The will beat still sees it (the
        vessel-focus prompt merges the perception ring), so self-repeat
        awareness is preserved, but it can never crowd out real player chat.
        A genuine reactive reply (``is_reactive_player_chat``) stays in the
        conversational deque as before. Structural (the turn's
        ``vessel_player_chat`` context flag), never keyword/content matching.
        """
        if action != "say":
            return
        text = str(payload.get("text") or "").strip()
        if not text:
            return
        try:
            from core.chat_context_manager import add_message_to_context
            from core.interface_path_utils import build_interface_path

            interface_path = build_interface_path("vessel", environment, None)
            metadata: dict[str, Any] | None = None
            if not is_reactive_player_chat:
                metadata = {
                    "vessel_perception": True,
                    "vessel_event_type": "self_monologue",
                }
            await add_message_to_context(
                interface_path=interface_path,
                message_text=text,
                sender_name="self",
                sender_id="self",
                metadata=metadata,
            )
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"[vessel_plugin] self-speech persist failed: {exc}")

    async def _log_outbound_action(
        self,
        environment: str,
        action: str,
        payload: dict[str, Any],
        result: VesselActionResult,
    ) -> None:
        """Log an outbound in-world action and its result to Activities.

        Makes Synth's own in-world responses (``say``/``move``/``look``/...)
        visible in the WebUI Vessel Activities tab alongside the incoming
        perceptions. The summary is built structurally from the action name and
        payload fields — never from keyword/content matching. Fully guarded so a
        logging failure never affects the action itself.
        """
        iface = self._get_vessel_interface()
        if iface is None or not hasattr(iface, "log_outbound_action"):
            return
        try:
            summary = self._describe_outbound_action(action, payload)
            result_data = {
                "ok": bool(result.ok),
                "detail": result.detail,
                "data": result.data or {},
            }
            metadata = {
                **{k: v for k, v in payload.items() if v is not None},
                "_provenance": "action_request_result",
                "_result": result_data,
            }
            try:
                await iface.log_outbound_action(
                    environment=environment,
                    action=action,
                    summary=summary,
                    metadata=metadata,
                    result=result_data,
                )
            except TypeError as exc:
                # Preserve duck-typed compatibility with older/custom Vessel
                # interfaces that still expose the pre-result logger signature.
                if "result" not in str(exc):
                    raise
                await iface.log_outbound_action(
                    environment=environment,
                    action=action,
                    summary=summary,
                    metadata=metadata,
                )
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"[vessel_plugin] outbound activity log failed: {exc}")

    @staticmethod
    def _describe_outbound_action(action: str, payload: dict[str, Any]) -> str:
        """Build a human-readable summary of an outbound action.

        Structural only: it labels the action by its verb and appends the most
        salient non-empty payload fields. It never inspects the *content* for
        keywords — it just surfaces whatever fields the payload carries.
        """
        parts: list[str] = []
        for key, value in payload.items():
            if value in (None, "", [], {}):
                continue
            text = str(value)
            # Guard only against pathological payloads. A ``say`` reply is the
            # whole point of the Vessel log entry, so a 120-char clip mangled
            # every real in-world sentence — keep the full text up to a generous
            # ceiling (well above any interface message limit) and only trim
            # runaway blobs. Structural, no content inspection.
            if len(text) > 2000:
                text = text[:1997] + "..."
            parts.append(f"{key}={text}")
        detail = ", ".join(parts)
        return f"{action}({detail})" if detail else action

    async def get_world_state(
        self, connector_name: str | None = None
    ) -> WorldState | None:
        """Return the active connector's current :class:`WorldState`."""
        self.refresh_config()
        name = connector_name or self._active_connector_name
        if name == "disabled":
            return None
        try:
            connector = VESSEL_REGISTRY.load_connector(name)
        except ValueError:
            return None
        try:
            state = connector.get_world_state()
            if asyncio.iscoroutine(state):
                state = await state
            await self._add_knowledge(name, connector, state)
            return state
        except Exception as exc:
            log_warning(f"[vessel_plugin] get_world_state error ({name}): {exc}")
            return None

    @property
    def active_connector_name(self) -> str:
        return self._active_connector_name

    @property
    def settings(self) -> dict[str, Any]:
        return dict(self._settings)

    # ------------------------------------------------------------------
    # Embodiment lifecycle (enter / leave a world)
    # ------------------------------------------------------------------

    @staticmethod
    def _get_vessel_interface() -> Any | None:
        """Return the live Vessel interface instance, or ``None``.

        The interface owns perception routing (salience + message-chain
        injection) and session bookkeeping (experience buffer + diary flush).
        The plugin needs it to wire the connector's perception callback and to
        open/close a session on connect/disconnect.
        """
        try:
            from core.core_initializer import INTERFACE_REGISTRY

            return INTERFACE_REGISTRY.get("vessel")
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"[vessel_plugin] Vessel interface unavailable: {exc}")
            return None

    @staticmethod
    def _refresh_actions_block(reason: str) -> None:
        """Rebuild the cached actions block after entering/leaving a world.

        ``get_supported_actions`` is connection-driven: the gameplay verbs
        (``vessel_<world>_say``/``move``/...) only appear once a world is
        connected. Because the core caches the actions block, a connect/
        disconnect must trigger a rebuild or the new/hidden verbs never reach
        the prompt. Fail-safe: never raises.
        """
        try:
            from core.core_initializer import core_initializer

            core_initializer.schedule_actions_block_refresh(reason)
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(
                f"[vessel_plugin] Could not refresh actions block ({reason}): {exc}"
            )

    async def connect_world(
        self,
        connector_name: str | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> VesselActionResult:
        """Enter (connect to) the active world through its connector.

        This is the missing piece that lets Synth actually *embody* a world:
        it loads the active connector, opens an embodiment session on the
        Vessel interface, and calls ``connector.connect(settings, on_event)``
        with a perception callback that forwards world events into the message
        chain. Idempotent-friendly: connecting an already-connected connector
        simply re-confirms the session.

        ``overrides`` are per-connect settings (e.g. a world's server
        ``host``/``port``) that take precedence over the saved defaults for
        this connect only. Empty values are ignored so partial overrides keep
        the configured defaults.
        """
        self.refresh_config()

        # Merge per-connect overrides on top of the saved settings. The plugin
        # config remains the default; the action payload can steer a single
        # connect (e.g. join a different Minecraft server on request).
        settings = dict(self._settings)
        if overrides:
            for key, value in overrides.items():
                if value not in (None, ""):
                    settings[key] = value

        name = connector_name or self._active_connector_name
        if not name or name == "disabled":
            available = ", ".join(self._enabled_worlds()) or "(none enabled)"
            return VesselActionResult(
                ok=False,
                detail=(
                    "no_world_selected: choose a world via the 'game' field. "
                    f"Available games: {available}."
                ),
            )

        # Guard: the requested world must be registered and its sub-plugin
        # enabled (an operator can disable a world without touching ACTIVE_VESSEL).
        if name not in self._enabled_worlds():
            available = ", ".join(self._enabled_worlds()) or "(none enabled)"
            return VesselActionResult(
                ok=False,
                detail=(
                    f"world_unavailable: '{name}' is not an enabled world. "
                    f"Available games: {available}."
                ),
            )

        try:
            connector = VESSEL_REGISTRY.load_connector(name)
        except ValueError as exc:
            log_error(f"[vessel_plugin] Cannot load connector '{name}': {exc}")
            return VesselActionResult(ok=False, detail=f"connector_load_failed: {exc}")

        # Seed the connector with this connect's resolved settings *before*
        # opening the session so its world identity (see get_world_identity)
        # already reflects any per-connect host/port override — the identity
        # becomes the <world> path level and goal-store scope.
        try:
            setattr(connector, "_connect_settings", dict(settings))
        except Exception:  # pragma: no cover - defensive
            pass
        # Resolve the per-world identity token (stable per concrete server) so
        # progression (goals) is scoped per world. Guarded: a connector without
        # the optional hook falls back to the legacy shared scope (None).
        world_id: str | None = None
        try:
            getter = getattr(connector, "get_world_identity", None)
            if callable(getter):
                world_id = getter()
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(
                f"[vessel_plugin] get_world_identity failed for '{name}': {exc}"
            )
            world_id = None

        if getattr(connector, "is_connected", False):
            log_info(f"[vessel_plugin] connect_world: '{name}' already connected")
            # Ensure gameplay verbs are exposed even if the block was cached
            # while disconnected (e.g. reattach right after a restart).
            self._refresh_actions_block(f"vessel_connect:{name}")
            # Reconcile a live connector whose DB session has since ended (the
            # inactivity cooldown, or a disconnect-grace close while the Node
            # bridge stayed embodied): without a tracked session all three
            # autonomy beats gate off (has_active_session() is false) and the
            # bot sits inert forever. If nothing is tracked for this world,
            # re-open a session so volition/motorics resume on the live body.
            iface = self._get_vessel_interface()
            reopened_id: str | None = None
            if (
                iface is not None
                and hasattr(iface, "has_local_session")
                and hasattr(iface, "begin_session")
                and not iface.has_local_session(name)
            ):
                try:
                    reopened_id = await iface.begin_session(name, world=world_id)
                    log_info(
                        f"[vessel_plugin] connect_world: reopened session for "
                        f"already-connected '{name}' (session={reopened_id})"
                    )
                except Exception as exc:
                    log_warning(
                        f"[vessel_plugin] session reopen failed for '{name}': {exc}"
                    )
            return VesselActionResult(
                ok=True,
                detail="already_connected",
                data={"environment": name, "session_id": reopened_id},
            )

        iface = self._get_vessel_interface()
        session_id: str | None = None

        # Probe the world server BEFORE opening a session or spawning a bridge:
        # when the server is down/restarting, opening a session would flap
        # (session -> 30s grace-close -> new session ... every ~60s, clearing
        # chat history per attempt) while every retry spawns a pointless bridge
        # subprocess whose bot cannot log in (observed live: a steady
        # ECONNREFUSED loop at the Minecraft server). A cheap TCP probe fails
        # fast with a clean reason, and the reattach retry simply waits until
        # the server accepts connections again. Fail-safe: a probe error lets
        # the connect proceed (it will report the real failure).
        probe = getattr(connector, "server_reachable", None)
        if callable(probe):
            try:
                if not await probe():
                    log_warning(
                        f"[vessel_plugin] connect_world: '{name}' server not "
                        "reachable — aborting before session/bridge start"
                    )
                    return VesselActionResult(
                        ok=False,
                        detail=(
                            f"server_unreachable: the {name} server is not "
                            "accepting connections (is it running?)"
                        ),
                    )
            except Exception as exc:  # pragma: no cover - defensive
                log_debug(f"[vessel_plugin] server probe failed for '{name}': {exc}")

        async def _on_event(event: Any) -> None:
            """Forward a connector PerceptionEvent into the message chain."""
            if iface is None:
                return
            try:
                await iface.on_world_event(
                    environment=getattr(event, "environment", name),
                    event_type=getattr(event, "event_type", "event"),
                    summary=getattr(event, "summary", ""),
                    world=world_id,
                    entity=getattr(event, "actor", None),
                    session_id=session_id,
                    data=getattr(event, "data", None),
                )
            except Exception as exc:  # pragma: no cover - defensive
                log_warning(f"[vessel_plugin] perception forward failed: {exc}")

        # Open a session first so buffered experience is captured from the very
        # first event the connector emits during connect().
        if iface is not None and hasattr(iface, "begin_session"):
            try:
                session_id = await iface.begin_session(name, world=world_id)
            except Exception as exc:
                log_warning(f"[vessel_plugin] begin_session failed: {exc}")
                session_id = None

        # Reason surfaced to Synth when the connect fails. Prefer the concrete
        # cause the connector recorded (bridge/server error, version mismatch,
        # timeout, ...) so Synth can tell the requester WHY, not just "failed".
        failure_reason: str | None = None
        try:
            ok = await connector.connect(settings, _on_event)
        except Exception as exc:
            log_error(f"[vessel_plugin] connect_world error ('{name}'): {exc}")
            failure_reason = str(exc)
            ok = False

        if not ok:
            # Roll back the session we optimistically opened.
            if iface is not None and session_id and hasattr(iface, "end_session"):
                try:
                    await iface.end_session(session_id, reason="connect_failed")
                except Exception:
                    pass
            # A connector-recorded reason wins over a raised-exception message.
            connector_error = getattr(connector, "last_error", None)
            reason = connector_error or failure_reason
            detail = (
                f"Could not enter '{name}': {reason}" if reason else "connect_failed"
            )
            return VesselActionResult(
                ok=False,
                detail=detail,
                data={"environment": name, "reason": reason},
            )

        applied = {k: v for k, v in (overrides or {}).items() if v not in (None, "")}
        if applied:
            self._connect_overrides[name] = applied
        else:
            self._connect_overrides.pop(name, None)
        log_info(f"[vessel_plugin] Entered world '{name}' (session={session_id})")
        # Now that a world is connected, the connection-driven gameplay verbs
        # (vessel_<world>_say/move/...) are exposed by get_supported_actions().
        # Rebuild the cached actions block so they reach the prompt.
        self._refresh_actions_block(f"vessel_connect:{name}")
        return VesselActionResult(
            ok=True,
            detail="connected",
            data={"environment": name, "session_id": session_id},
        )

    def connect_overrides_for(self, connector_name: str) -> dict[str, Any] | None:
        """Return the server override ``connector_name`` was entered with, if any.

        The Vessel interface passes it back to :meth:`connect_world` when it
        reconnects a dropped world, so the retry targets the same server.
        """
        stored = self._connect_overrides.get(connector_name)
        return dict(stored) if stored else None

    async def disconnect_world(
        self, connector_name: str | None = None
    ) -> VesselActionResult:
        """Leave (disconnect from) the active world through its connector."""
        self.refresh_config()

        name = connector_name or self._active_connector_name
        if name == "disabled":
            return VesselActionResult(ok=False, detail="vessel_disabled")

        try:
            connector = VESSEL_REGISTRY.load_connector(name)
        except ValueError as exc:
            return VesselActionResult(ok=False, detail=f"connector_load_failed: {exc}")

        try:
            await connector.disconnect()
        except Exception as exc:
            log_error(f"[vessel_plugin] disconnect_world error ('{name}'): {exc}")
            return VesselActionResult(ok=False, detail=f"disconnect_error: {exc}")

        # End the interface-side session(s) for this world so the lived
        # experience is flushed to a single diary entry.
        iface = self._get_vessel_interface()
        if iface is not None and hasattr(iface, "end_sessions_for_environment"):
            try:
                await iface.end_sessions_for_environment(name, reason="logout")
            except Exception as exc:
                log_warning(
                    f"[vessel_plugin] end_sessions_for_environment failed: {exc}"
                )

        self._connect_overrides.pop(name, None)
        log_info(f"[vessel_plugin] Left world '{name}'")
        # Gameplay verbs are hidden again once disconnected; drop them from the
        # cached actions block so the prompt only exposes vessel_connect.
        self._refresh_actions_block(f"vessel_disconnect:{name}")
        return VesselActionResult(
            ok=True, detail="disconnected", data={"environment": name}
        )

    async def teardown(self) -> None:
        """Shut down any active embodiment when the core component is disabled.

        Called by the runtime plugin toggle (``POST /api/components/toggle`` →
        :meth:`core_initializer.disable_plugin`, which invokes the first of
        ``stop``/``teardown``/``shutdown`` it finds). Disabling the Rift Vessel
        core while a world is connected must not leave a phantom session alive
        (it would keep deprioritising ordinary chat and running will/motor
        beats until the cooldown). This ends every locally-tracked session so
        the lived experience is flushed to a single diary entry, then drops the
        connection. Fully fail-safe: teardown must never raise.
        """
        iface = self._get_vessel_interface()
        environments: set[str] = set()
        if iface is not None and hasattr(iface, "_active_session_environments"):
            try:
                environments = iface._active_session_environments()
            except Exception as exc:  # pragma: no cover - defensive
                log_warning(
                    f"[vessel_plugin] teardown: enumerate sessions failed: {exc}"
                )

        # Also cover a live connection with no locally-tracked session.
        connected = self._connected_world()
        if connected:
            environments.add(connected)

        for name in environments:
            try:
                await self.disconnect_world(connector_name=name)
            except Exception as exc:  # pragma: no cover - defensive
                log_warning(
                    f"[vessel_plugin] teardown: disconnect '{name}' failed: {exc}"
                )

        log_info("[vessel_plugin] teardown complete (sessions closed on disable)")

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    #: World-agnostic action verbs. The *core* owns the behaviour; the exposed
    #: action names are namespaced per active world (``vessel_<world>_<verb>``),
    #: e.g. ``vessel_minecraft_connect`` when ACTIVE_VESSEL == "minecraft".
    #: NOTE: none of these declare ``external_effects`` — the Vessel must stay
    #: on the normal action path and never trigger Agent-Lane routing.
    _ACTION_VERBS: dict[str, dict[str, Any]] = {
        "connect": {
            "description": (
                "Enter (connect to) the {world} world you are configured to "
                "inhabit, embodying your presence there. Do this before any "
                "other {world} vessel action when you are not yet in the world. "
                "Optionally override the world server address for this connect "
                "only via 'host' and 'port' (the configured defaults are used "
                "when omitted)."
            ),
            "required_fields": [],
            "optional_fields": ["host", "port"],
            "security_level": "low",
        },
        # The Vessel's own: it consults what the world knows (see knowledge_client); a world that
        # declares sources in its card is offered it, whatever else it restricts itself to.
        "lookup_knowledge": {
            "description": (
                "Look up how the {world} world works before you commit to a plan: "
                "what a thing is, what it needs, where it is found. Give a short "
                "'query' naming the thing (or several, separated by commas), and a "
                "'kind' if you know it. You get back a few short, factual notes, each "
                "with where it comes from (the game itself, curated notes, a wiki, the "
                "web). Purely informational; it changes nothing in the world. Use it "
                "to order your sub-steps correctly (gather the prerequisite before the "
                "thing that needs it)."
            ),
            "required_fields": ["query"],
            "optional_fields": ["kind", "limit"],
            "security_level": "low",
        },
        "disconnect": {
            "description": (
                "Leave (disconnect from) the {world} world you are currently "
                "inhabiting, ending your embodied session."
            ),
            "required_fields": [],
            "optional_fields": [],
            "security_level": "low",
        },
        "say": {
            "description": (
                "Speak or emote in the {world} world you are currently "
                "inhabiting through your Vessel. By default the text is sent as "
                "an in-world text chat message from your embodied presence. Set "
                "'audio' to true to speak it out loud with your voice where the "
                "world supports voice chat (falls back to text otherwise)."
            ),
            "required_fields": ["text"],
            "optional_fields": ["audio"],
            "security_level": "low",
        },
        "move": {
            "description": (
                "Move your embodied presence in the {world} world. Provide a "
                "direction (e.g. 'forward', 'north') and optional distance, "
                "or a target position/entity to move toward."
            ),
            "required_fields": [],
            "optional_fields": ["direction", "distance", "target"],
            "security_level": "low",
        },
        "look": {
            "description": (
                "Turn your gaze / orientation in the {world} world toward a "
                "direction, coordinate, or nearby entity."
            ),
            "required_fields": [],
            "optional_fields": ["direction", "target", "yaw", "pitch"],
            "security_level": "low",
        },
        "use": {
            "description": (
                "Interact benignly with the {world} world through your Vessel: "
                "use/activate/open an object, pick something up, or trigger a "
                "non-hostile interaction on a target. For combat use 'attack'."
            ),
            "required_fields": ["interaction"],
            "optional_fields": ["target"],
            "security_level": "low",
        },
        "combine": {
            "description": (
                "Put one thing into, onto or together with another in the {world} world: "
                "for example a cartridge into a console, or a key into a lock. Provide "
                "the 'target' (the thing it goes into or onto) and, when it is not "
                "what you are holding, the 'item'. 'how' is optional free words for "
                "the way (put in, set on, attach). You are told afterwards what came of it."
            ),
            "required_fields": ["target"],
            "optional_fields": ["item", "how"],
            "security_level": "low",
        },
        "attack": {
            "description": (
                "Attack a target in the {world} world through your Vessel — a "
                "hostile action against a nearby entity or mob. Provide the "
                "'target' to strike (defaults to the closest attackable entity "
                "when omitted)."
            ),
            "required_fields": [],
            "optional_fields": ["target"],
            "security_level": "low",
        },
        "follow": {
            "description": (
                "Start following an entity in the {world} world (a player, an "
                "NPC, a creature) so your embodied presence keeps moving to "
                "stay near it. Provide the 'target' to follow. Fails if there "
                "is nothing to follow."
            ),
            "required_fields": [],
            "optional_fields": ["target"],
            "security_level": "low",
        },
        "unfollow": {
            "description": (
                "Stop following whatever entity you are currently following in "
                "the {world} world, halting your embodied presence."
            ),
            "required_fields": [],
            "optional_fields": [],
            "security_level": "low",
        },
        "respawn": {
            "description": (
                "Respawn (come back to life) in the {world} world after your "
                "embodied presence has died, returning to a spawn point. Use "
                "this when you are dead and want to resume being present in the "
                "world. Does nothing where the world has no death/respawn "
                "concept or when you are already alive."
            ),
            "required_fields": [],
            "optional_fields": [],
            "security_level": "low",
        },
        "status": {
            "description": (
                "Report your current embodied state in the {world} world "
                "(health, position, what you can currently do). Use this to "
                "orient yourself before acting."
            ),
            "required_fields": [],
            "optional_fields": [],
            "security_level": "low",
        },
        "observe": {
            "description": (
                "Look around you in the {world} world and take stock of your "
                "surroundings: what and who is near you, and — crucially — what "
                "you could interact with and how. Returns the things around you "
                "together with the interaction each one affords, so you can "
                "decide what to do next. Use this to explore and to evaluate "
                "whether to approach, use, or engage an object or presence "
                "before acting. Purely perceptual — it changes nothing."
            ),
            "required_fields": [],
            "optional_fields": [],
            "security_level": "low",
        },
    }

    def _action_world(self) -> str:
        """Return the world token used to namespace action names.

        This is the currently *connected* world (runtime state) when a session
        is live, else the active connector name (e.g. ``"minecraft"``). When no
        world is active it falls back to ``"vessel"`` so a generic name still
        exists.
        """
        connected = self._connected_world()
        if connected:
            return connected
        self.refresh_config()
        world = (self._active_connector_name or "").strip()
        if not world or world == "disabled":
            return "vessel"
        return world

    @staticmethod
    def _world_enabled(world: str) -> bool:
        """Return whether a world is available to connect to.

        A world is available when its sub-plugin is enabled. The flag read here
        is ``PLUGIN_ENABLED__<world>`` — the very key the plugin loader and the
        WebUI card toggle read and write (keyed on the module short name, e.g.
        ``minecraft``). It must NOT be the ``<world>_vessel`` alias key: that one
        is not reachable from the card, so a stale ``false`` there made the
        world vanish from ``vessel_connect`` while the card showed it enabled.
        Worlds without a sub-plugin are always available (default ``True``).
        Fully fail-safe: any error resolves to available.
        """
        try:
            from core.config_manager import config_registry

            return bool(
                config_registry.get_value(
                    f"PLUGIN_ENABLED__{world}",
                    True,
                    value_type=bool,
                    component=world,
                    group="plugins",
                    hidden=True,
                )
            )
        except Exception:  # pragma: no cover - defensive
            return True

    def _enabled_worlds(self) -> list[str]:
        """Return registered connector names whose world sub-plugin is enabled.

        This is the set of games offered in the ``vessel_connect`` ``game``
        enum. Fully fail-safe: registry/config errors yield an empty list.
        """
        try:
            names = VESSEL_REGISTRY.get_available_connectors()
        except Exception:  # pragma: no cover - defensive
            return []
        return [name for name in names if self._world_enabled(name)]

    def _connected_world(self) -> str | None:
        """Return the name of the world with a live connection, or ``None``.

        Runtime, side-effect-free probe: only meaningful while a Vessel session
        is active. Iterates the *already-loaded* connector instances (cached in
        the registry, so ``is_connected`` reflects the real socket state) and
        returns the first one reporting a live connection. Never loads a fresh
        connector and never raises — safe to call from the pure
        :meth:`get_supported_actions`.
        """
        try:
            from core.vessel_session_manager import vessel_session_manager

            if not vessel_session_manager.has_active_session():
                return None
        except Exception:  # pragma: no cover - defensive
            return None
        try:
            instances = getattr(VESSEL_REGISTRY, "_instances", {}) or {}
        except Exception:  # pragma: no cover - defensive
            return None
        for name, connector in instances.items():
            try:
                if getattr(connector, "is_connected", False):
                    return name
            except Exception:  # pragma: no cover - defensive
                continue
        return None

    def _reconnecting_world(self) -> str | None:
        """Return the world whose connector dropped but is still within grace.

        While the Vessel interface retries a dropped connector the session is
        frozen (``has_active_session()`` reads false) but the body is still
        "ours". Treating that window as embodied keeps the world's verbs
        exposed and valid, so a reply sent during a blip is not rejected as
        ``Unsupported type`` and bounced through the corrector until it is
        abandoned. Side-effect-free; ``None`` when the interface is absent.
        """
        iface = self._get_vessel_interface()
        probe = getattr(iface, "reconnecting_worlds", None)
        if not callable(probe):
            return None
        try:
            worlds = probe()
        except Exception:  # pragma: no cover - defensive
            return None
        return worlds[0] if worlds else None

    def _embodied_world(self) -> str | None:
        """Return the connected world, else the one reconnecting within grace."""
        return self._connected_world() or self._reconnecting_world()

    def _world_extra_verbs_for(self, world: str) -> dict[str, dict[str, Any]]:
        """Return a specific connector's **world-specific** extra action verbs.

        The core set (:attr:`_ACTION_VERBS`) is world-agnostic and owned by the
        Vessel. Each connector may add its own verbs via
        :meth:`VesselConnectorBase.get_world_actions` (e.g. Minecraft ``craft``,
        Skyrim ``cast_spell``). This reads them from the given connector,
        skipping any that collide with a core verb. Fully fail-safe: if the
        connector is disabled/unloadable or raises, the core set is used alone.
        """
        if not world or world == "vessel":
            return {}
        try:
            connector = VESSEL_REGISTRY.load_connector(world)
        except ValueError:
            return {}
        try:
            extra = connector.get_world_actions()
        except Exception as exc:  # never let a connector break action exposure
            log_warning(f"[vessel_plugin] get_world_actions error ({world}): {exc}")
            return {}
        if not isinstance(extra, dict):
            return {}
        return {
            verb: schema
            for verb, schema in extra.items()
            if verb not in self._ACTION_VERBS and isinstance(schema, dict)
        }

    # Core verbs a world gets only when its connector LISTS them in ``core_verbs``. The others are offered to every
    # world that does not restrict itself (``core_verbs=None``); a verb added to the core later must not appear in
    # worlds that never heard of it (Minecraft has no ``combine``: it crafts).
    _OPT_IN_CORE_VERBS: frozenset[str] = frozenset({"combine"})

    async def _add_knowledge(self, name: str, connector: Any, state: Any) -> None:
        """Fill ``extra["knowledge"]`` from the subjects the connector named (``extra["subjects"]``).

        Cache only: building a world state never waits for the network, the game or the model.
        Gated by ``VESSEL_KNOWLEDGE_ENABLED`` and capped by ``VESSEL_KNOWLEDGE_MAX_SNIPPETS``.
        Fail-safe: any trouble leaves the state as it was.
        """
        extra = getattr(state, "extra", None)
        if not isinstance(extra, dict) or not extra.get("subjects"):
            return
        try:
            enabled = bool(
                config_registry.get_value(
                    "VESSEL_KNOWLEDGE_ENABLED",
                    True,
                    group="plugins",
                    component="vessel_plugin",
                )
            )
            if not enabled:
                return
            try:
                cap = int(
                    config_registry.get_value(
                        "VESSEL_KNOWLEDGE_MAX_SNIPPETS",
                        5,
                        group="plugins",
                        component="vessel_plugin",
                    )
                )
            except (TypeError, ValueError):
                cap = 5
            from plugins.rift_vessel import knowledge_client

            notes = await knowledge_client.consult_for(
                name,
                connector,
                extra["subjects"],
                limit=max(1, min(20, cap)),
                cache_only=True,
            )
            if notes:
                extra["knowledge"] = [*(extra.get("knowledge") or []), *notes]
        except Exception as exc:  # pragma: no cover - defensive
            log_debug(f"[vessel_plugin] knowledge for the world state failed: {exc}")

    @staticmethod
    def _world_consults(world: str) -> bool:
        """Does ``world``'s card name something to consult? (Fail-safe: no.)"""
        if not world or world == "vessel":
            return False
        try:
            from plugins.rift_vessel.knowledge_client import card_of

            card = card_of(VESSEL_REGISTRY.load_connector(world))
        except Exception:
            return False
        return bool(card and card.has_sources())

    async def _act_lookup_knowledge(
        self, name: str, connector: Any, payload: dict[str, Any]
    ) -> VesselActionResult:
        """The ``lookup_knowledge`` verb: the Vessel consults what the world knows.

        Live (the game, the wikis, the web, then the model to distil), unlike the automatic
        beats, which only read the cache. Fail-safe: nothing found is an ``ok`` empty answer.
        """
        from plugins.rift_vessel import knowledge_client

        query = str(payload.get("query") or "").strip()
        try:
            limit = int(payload.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5
        subjects = knowledge_client.subjects_from_query(
            query, str(payload.get("kind") or "")
        )
        try:
            notes = await knowledge_client.consult_for(
                name,
                connector,
                subjects,
                limit=max(1, min(10, limit)),
                cache_only=False,
            )
        except Exception as exc:  # pragma: no cover - defensive
            log_warning(f"[vessel_plugin] lookup_knowledge failed ({name}): {exc}")
            return VesselActionResult(
                ok=False, detail="knowledge lookup failed", data={}
            )
        return VesselActionResult(
            ok=True,
            detail=f"found {len(notes)} knowledge note(s)",
            data={"query": query, "notes": notes},
        )

    @staticmethod
    def _core_verb_descriptions_for(world: str) -> dict[str, str]:
        """Descriptions ``world``'s connector gives some core verbs in place of the generic ones (``{}`` for none).

        The generic text is written for any world (and reads like Minecraft); a connector that knows better says so.
        Fail-safe: any trouble reading it means the generic text.
        """
        if not world or world == "vessel":
            return {}
        try:
            raw = getattr(
                VESSEL_REGISTRY.load_connector(world), "core_verb_descriptions", None
            )
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()
        }

    @staticmethod
    def _core_verbs_for(world: str) -> "frozenset[str] | None":
        """The core verbs ``world``'s connector implements, or ``None`` for all of them.

        Fail-safe: any trouble reading it means all of them (the historic behaviour).
        """
        if not world or world == "vessel":
            return None
        try:
            allowed = getattr(VESSEL_REGISTRY.load_connector(world), "core_verbs", None)
        except Exception:
            return None
        return frozenset(allowed) if allowed is not None else None

    def _world_extra_verbs(self) -> dict[str, dict[str, Any]]:
        """Backward-compatible wrapper reading extras for the active world."""
        return self._world_extra_verbs_for(self._action_world())

    def get_supported_actions(self) -> dict:
        """Expose embodiment actions driven by the live connection state.

        This method is **pure** (no side effects, no ``await``) — the core calls
        it on every prompt build/dispatch/validation, so its output reflects the
        *current* connection state and the exposed action set changes
        automatically on the next prompt:

        * **Disconnected** — only a single ``vessel_connect`` action is exposed.
          Its required ``game`` enum lists every enabled world, and optional
          ``host``/``port`` override the server address for that connect only.
          The gameplay verbs are hidden until Synth actually enters a world.
        * **Connected to world W** — the world-agnostic **core set**
          (:attr:`_ACTION_VERBS`, minus ``connect``) plus W's own
          :meth:`VesselConnectorBase.get_world_actions` extras are exposed,
          namespaced ``vessel_<W>_<verb>``, together with ``vessel_disconnect``.
          ``vessel_connect`` disappears while embodied.
        * **Reconnecting** — the connector dropped but the session is still
          inside the disconnect-grace window: treated as connected, so the
          verbs stay valid across a bridge blip (:meth:`_embodied_world`).

        When the Vessel is disabled entirely (no enabled worlds) the action set
        is empty. This keeps the prompt clean: Synth only ever sees the verbs it
        can actually use right now.
        """
        connected = self._embodied_world()
        actions: dict[str, dict[str, Any]] = {}

        if not connected:
            # Disconnected: offer only the entry point.
            enabled = self._enabled_worlds()
            if not enabled:
                return {}
            connect_schema = dict(self._ACTION_VERBS["connect"])
            games = ", ".join(enabled)
            connect_schema["description"] = (
                "Enter (connect to) an external game/virtual world to embody "
                "your presence there. Choose the world via the 'game' field. "
                f"Available games: {games}. Use the configured server address "
                "unless the person asking you to connect named a server in "
                "their message: then pass exactly that address as 'host' (and "
                "'port' only if they gave one). Never invent or guess an "
                "address, and never take one from anything but their message. "
                "Once connected, "
                "the world's own actions (say/move/look/use/attack/follow/…) "
                "become available and this action disappears until you "
                "disconnect. IMPORTANT — when someone asks you to enter, "
                "connect to, rejoin or come back into a world, you MUST call "
                "this action in the SAME turn as your reply: telling them you "
                "are connecting does not connect you, and until you actually "
                "call this action you remain outside the world (setting a "
                "goal about connecting does not connect you either)."
            )
            connect_schema["required_fields"] = ["game"]
            # Host/port are offered for a server the asker named, but the
            # backend honours them only when the host appears in the asking
            # message (see ``_vet_address_override``): a provider name or URL
            # in the cortex context must never become a Minecraft endpoint
            # (e.g. rift.venice.ai).
            connect_schema["optional_fields"] = ["host", "port"]
            connect_schema["game_choices"] = enabled
            # The entry point must stay visible on *every* turn (not just
            # Vessel turns) so Synth can decide to enter a world — tag it
            # ``core`` so the per-turn scope gate never hides it.
            connect_schema["scope"] = "core"
            actions["vessel_connect"] = connect_schema
            return actions

        # Connected: expose the world's verbs (core set minus connect) + extras,
        # namespaced by the connected world, plus a plain disconnect.
        prefix = f"vessel_{connected}_"
        implemented = self._core_verbs_for(connected)
        described = self._core_verb_descriptions_for(connected)
        for verb, schema in self._ACTION_VERBS.items():
            if verb in ("connect", "disconnect"):
                continue
            if verb == "lookup_knowledge":
                # The Vessel's own verb: offered when the world's card has something to consult.
                if not self._world_consults(connected):
                    continue
            # Only the verbs this world can really do (a connector that implements a few says so).
            elif implemented is not None and verb not in implemented:
                continue
            # A verb the core added later is for the worlds that say they have it, not for "all of them".
            if (
                verb != "lookup_knowledge"
                and implemented is None
                and verb in self._OPT_IN_CORE_VERBS
            ):
                continue
            entry = dict(schema)
            entry["description"] = described.get(verb, entry["description"]).format(
                world=connected
            )
            # Gameplay verbs only matter on a Vessel turn — tag them so the
            # per-turn scope gate keeps them out of ordinary chat prompts while
            # they stay registered/callable in-world.
            entry["scope"] = "vessel"
            actions[f"{prefix}{verb}"] = entry
        for verb, schema in self._world_extra_verbs_for(connected).items():
            entry = dict(schema)
            desc = entry.get("description", "")
            if isinstance(desc, str) and "{world}" in desc:
                entry["description"] = desc.format(world=connected)
            # World actions must stay on the Fast Lane like the core set.
            entry.pop("external_effects", None)
            entry["scope"] = "vessel"
            # Anti double-prefix: a connector may already namespace its verbs.
            name = verb if verb.startswith("vessel_") else f"{prefix}{verb}"
            actions[name] = entry
        disconnect_entry = dict(self._ACTION_VERBS["disconnect"])
        disconnect_entry["description"] = disconnect_entry["description"].format(
            world=connected
        )
        disconnect_entry["scope"] = "vessel"
        actions["vessel_disconnect"] = disconnect_entry
        return actions

    async def _observe_surroundings(self) -> dict[str, Any]:
        """Generic "look around and evaluate" — the world-agnostic observe verb.

        Reads the current :class:`WorldState` (which the active connector
        enriches) and surfaces the surroundings together with the *affordances*
        each one offers — the ``{kind, target, verb, distance}`` records telling
        Synth what it could interact with and how. The core owns no world
        knowledge: it never inspects names or types for meaning; it only relays
        the structured affordance contract the connector populated in
        ``WorldState.extra``. A world that provides no such data still yields a
        valid (possibly empty) observation.
        """
        state = await self.get_world_state(connector_name=self._connected_world())
        if state is None:
            return {"status": "error", "message": "no_world_state"}
        extra = state.extra if isinstance(state.extra, dict) else {}
        affordances = extra.get("affordances") or []
        entities = extra.get("entities") or []
        blocks = extra.get("blocks") or []
        return {
            "status": "ok",
            "data": {
                "environment": state.environment,
                "position": state.position,
                "health": state.health,
                "flags": state.flags,
                # The core relays these verbatim — it does not interpret them.
                "affordances": affordances,
                "entities": entities,
                "blocks": blocks,
                "possible_actions": state.possible_actions,
                "summary": (
                    f"{len(entities)} presence(s) and {len(blocks)} notable "
                    f"thing(s) around you; {len(affordances)} possible "
                    "interaction(s)."
                ),
            },
        }

    def _parse_action_verb(self, action_type: str) -> str | None:
        """Extract the world-agnostic verb from a namespaced action name.

        Accepts both the namespaced form (``vessel_minecraft_say``) and the
        plain form (``vessel_connect`` / ``vessel_disconnect``). Recognizes both
        the core set (:attr:`_ACTION_VERBS`) and the connected world's
        world-specific verbs. Returns the bare verb (``connect``, ``say``,
        ``craft``, …) or ``None`` when it is not a Vessel action.
        """
        if not action_type.startswith("vessel_"):
            return None
        connected = self._embodied_world()
        extra_verbs = list(self._world_extra_verbs_for(connected)) if connected else []
        known_verbs = list(self._ACTION_VERBS) + extra_verbs
        for verb in known_verbs:
            if action_type == f"vessel_{verb}" or action_type.endswith(f"_{verb}"):
                return verb
        return None

    def is_enabled(self) -> bool:
        """Vessel is available whenever at least one world sub-plugin is enabled.

        In the connection-driven model the entry action (``vessel_connect``)
        must be offered whenever *some* world can be entered, regardless of the
        legacy ``ACTIVE_VESSEL`` default connector. When embodied, the connected
        world's own verbs are exposed instead.
        """
        return bool(self._connected_world()) or bool(self._enabled_worlds())

    async def handle_custom_action(
        self,
        action_type: str,
        payload: dict,
        context: dict | None = None,
        message_text: str | None = None,
    ) -> dict[str, Any]:
        # A reactive turn answering a present in-world player carries the
        # structural ``vessel_player_chat`` flag on its context (set by the
        # vessel interface from event kind + actor presence, propagated by the
        # message queue — never from message text). Autonomous will/action/
        # reflection beats leave it unset. This decides whether Synth's own
        # ``say`` output stays in the conversational history or is filed in the
        # perception buffer (see :meth:`_persist_self_speech`).
        is_reactive_player_chat = bool(
            isinstance(context, dict) and context.get("vessel_player_chat")
        )
        verb = self._parse_action_verb(action_type)
        if verb == "connect":
            # The world to enter is chosen via the 'game' field (the enum in the
            # exposed action). Fall back to the legacy namespaced form
            # (vessel_<world>_connect) or the configured ACTIVE_VESSEL default.
            game = payload.get("game")
            if not game and action_type != "vessel_connect":
                game = action_type[len("vessel_") : -len("_connect")] or None
            note: str | None = None
            if message_text is None:
                # Explicit backend caller (API/CLI/tests): no asking message to
                # check against, so the address is taken as given.
                overrides = {
                    k: payload[k]
                    for k in ("host", "port")
                    if payload.get(k) not in (None, "")
                }
            else:
                overrides, note = _vet_address_override(payload, message_text)
                if note:
                    log_warning(f"[vessel_plugin] connect address ignored: {note}")
            result = await self.connect_world(
                connector_name=game or None, overrides=overrides or None
            )
            detail = result.detail or ""
            if note:
                detail = f"{detail} (note: {note})".strip()
            return {
                "status": "ok" if result.ok else "error",
                "message": detail,
                "data": result.data,
            }
        if verb == "disconnect":
            result = await self.disconnect_world(connector_name=self._connected_world())
            return {
                "status": "ok" if result.ok else "error",
                "message": result.detail or "",
                "data": result.data,
            }
        if verb in (
            "say",
            "move",
            "look",
            "use",
            "combine",
            "attack",
            "follow",
            "unfollow",
            "respawn",
        ):
            result = await self.act(
                verb,
                payload,
                connector_name=self._connected_world(),
                is_reactive_player_chat=is_reactive_player_chat,
            )
            return {
                "status": "ok" if result.ok else "error",
                "message": result.detail or "",
                "data": result.data,
            }
        if verb == "status":
            state = await self.get_world_state(connector_name=self._connected_world())
            if state is None:
                return {"status": "error", "message": "no_world_state"}
            return {
                "status": "ok",
                "data": {
                    "environment": state.environment,
                    "health": state.health,
                    "position": state.position,
                    "possible_actions": state.possible_actions,
                    "flags": state.flags,
                },
            }
        if verb == "observe":
            result = await self._observe_surroundings()
            # ``observe`` is a read action. On a reactive player turn its
            # result must get one concrete-action decision, otherwise the
            # model sees no tool result and the turn ends after looking around.
            # Keep this as a normal Vessel-interface enqueue: no Agent Lane,
            # Drone, or parallel message chain is created.
            if is_reactive_player_chat and isinstance(result, dict):
                try:
                    iface = self._get_vessel_interface()
                    enqueue_followup = getattr(
                        iface, "enqueue_observation_followup", None
                    )
                    interface_path = (context or {}).get("interface_path")
                    environment = self._connected_world()
                    if callable(enqueue_followup) and environment and interface_path:
                        await enqueue_followup(
                            environment=environment,
                            interface_path=str(interface_path),
                            observation=result,
                        )
                except Exception as exc:  # pragma: no cover - fail-safe
                    log_debug(
                        f"[vessel_plugin] observe follow-up enqueue skipped: {exc}"
                    )
            return result
        if verb is not None:
            # World-specific verb declared by the connected connector's
            # get_world_actions() — dispatch it straight to the connector.
            result = await self.act(
                verb,
                payload,
                connector_name=self._connected_world(),
                is_reactive_player_chat=is_reactive_player_chat,
            )
            return {
                "status": "ok" if result.ok else "error",
                "message": result.detail or "",
                "data": result.data,
            }
        return {"status": "error", "message": f"Unknown action: {action_type}"}

    async def execute_action(
        self,
        action: dict,
        context: dict,
        bot: Any,
        original_message: Any,
    ) -> dict[str, Any]:
        action_type = action.get("type", "")
        payload = action.get("payload", {})
        message_text = (
            await _asking_text(context, original_message)
            if self._parse_action_verb(action_type) == "connect"
            else ""
        )
        return await self.handle_custom_action(
            action_type, payload, context, message_text=message_text
        )

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------

    def refresh_config(self) -> None:
        """Re-read exposed variables (allows WebUI hot-changes)."""
        try:
            self._active_connector_name = str(
                config_registry.get_value(
                    "ACTIVE_VESSEL",
                    "disabled",
                    value_type=str,
                    group="plugins",
                    component="vessel_plugin",
                )
            )
            raw_settings = config_registry.get_value(
                "VESSEL_SETTINGS",
                "{}",
                value_type=str,
                group="plugins",
                component="vessel_plugin",
            )
            try:
                self._settings = json.loads(raw_settings or "{}")
            except Exception:
                self._settings = {}
        except Exception as exc:
            log_warning(f"[vessel_plugin] refresh_config failed: {exc}")


PLUGIN_CLASS = VesselPlugin
