# Little Farm Vessel connector

Wave 2 staged candidate. Not registered or applied by this lane.

## What this is

`connector.py` adapts the frozen Little Farm bridge listener (protocol v1,
`listener.py` / `protocol.py`) to the Rift Vessel connector contract.
`little_farm.py` is an optional sub-plugin that owns the listener lifecycle.

## Direction of connection

The game is the WebSocket **client**; Synth's listener is the **server** on
loopback. The listener must already be listening before Synth's
`vessel_connect` runs. The connector attaches to the already-listening
instance through the lifecycle singleton; it never starts a second listener
and never creates a parallel message queue.

## Disabled by default / fail closed

The listener bootstrap is off unless *both* are true:

- the `little_farm` plugin card is enabled (`PLUGIN_ENABLED__little_farm`), and
- `LITTLE_FARM_BRIDGE_ENABLED` is `true` (default `false`).

A non-empty `LITTLE_FARM_BRIDGE_TOKEN` is required; an empty token is a
startup error and nothing binds. The token is registered `sensitive` and is
never written to logs, `last_error`, action details or `WorldState`.

## Settings (real config API: `core.config_manager.config_registry`)

| Key | Default | Meaning |
|-----|---------|---------|
| `LITTLE_FARM_BRIDGE_ENABLED` | `false` | Bind the loopback listener |
| `LITTLE_FARM_BRIDGE_HOST` | `127.0.0.1` | Loopback only; non-loopback refuses |
| `LITTLE_FARM_BRIDGE_PORT` | `0` | Ephemeral in tests; configure for production |
| `LITTLE_FARM_BRIDGE_TOKEN` | empty | Dedicated bearer token (sensitive) |
| `LITTLE_FARM_PRINCIPAL_ID` | `synth` | Principal scoping the ledger |
| `LITTLE_FARM_WORLD_ID` | `little-farm` | Listener default world label |
| `LITTLE_FARM_CONNECT_TIMEOUT` | `30` | Seconds to wait for the game hello |

## Advertised verbs

Core verbs: `status`, `observe` only. World verbs are advertised **only** for
capabilities the connected game actually offered in its `hello`:
`observe_region`, `inspect_target`, `plant`, `harvest`, `command_status`.
Missing operations are never advertised. No `external_effects`.

`plant` and `harvest` are mutations: they are advertised only while the last
authoritative snapshot reports `ready: true` and mode `Assist` or `Autonomous`
(never in `Observe`). Both accept an optional `intent_id`; it is a transport
identity, never a gameplay argument. If omitted, the connector mints one and
returns it in `data.bridge.intent_id`. A retry that reuses an `intent_id` keeps
the same logical mutation; a blind retry while an outcome is unknown is refused
with `mutation_busy` and no new identity is minted. The unknown intent stays
fenced until `command_status` reports a terminal state. `command_status`'s
`intent_id` is a lookup target, not a transport id. Every result carries the
envelope in `data.bridge` (`intent_id`, `session_id`, `world_epoch`,
`attempt_id`, `status`).

## Explicitly not implemented

No body, no position, no health, no motor/reflex steps, no chat bubble, no
TTS, no say/buy/sell. `motor_step` is a no-op and `WorldState` carries no
`position`/`health`. Do not infer embodiment from a green transport test.


# Little Farm caretaker task stepper (T6, local only)

The connector exposes a **local, typed** task stepper through its normal adapter
boundary: `caretaker_create(task_id, steps)`, `caretaker_advance()`,
`caretaker_cancel(reason)`, `caretaker_preempt(reason)`, `caretaker_status()`,
`caretaker_clear()`, and `caretaker()`. No natural-language parsing, no new wire
verb, no model/provider call, no core initializer, no database.

The caller supplies a bounded list (1..64) of the four existing mutation verbs
`plant`, `harvest`, `buy_seed`, `sell`. Every logical step gets one stable
`intent_id` at creation, reused across timeout/retry/reconciliation. At most one
step awaits a terminal result; `pending`/`accepted`/`running`/`unknown` are never
success. The next step is dispatched only after the current intent is reconciled
to an exact committed/refused/cancelled terminal outcome through the existing
`command_status` query with matching intent, session and world epoch. A repeated
tick never mints a new identity; a same-id changed normalized plan is a conflict.

Policy authority is **not** granted here. Limits, budgeting, region fences and
the explicit local arm approval remain game-side and are enforced by the game
even if this runner is bypassed. This module cannot arm, widen or approve a
policy. Local cancel and conversation preemption only suppress future steps:
they never claim a remote rewind, and committed steps stay committed. Task
memory is bounded (one task, explicit `clear()`, 16-entry outcome ring).

## Concurrency contract (round1 repair)

`caretaker_advance()` is single-flight: an `asyncio.Lock` serializes ticks, so
two simultaneous calls cannot dispatch the same logical step or commit it
twice. Every lifecycle transition (`create`, `cancel`, `preempt`, `clear`)
advances a generation counter. After each `await` on the connector's real typed
action and on `command_status`, the stepper rechecks that the exact task object,
generation and live (`ready`/`pending`) state still match; only then may it
record a terminal outcome or dispatch the next step. If the task was preempted,
cancelled, cleared or replaced while awaiting, the late result is recorded in
the bounded ring as `suppressed` with its real bridge status and intent (honest
terminal truth), but it never resurrects the old task, never advances its
index, and never mutates a replacement plan. No remote await is cancelled and
no rollback is claimed.

## Pre-transmission refusal (round2)

A result whose detail is an exact real-adapter pre-send refusal
(`not_connected`, `unsupported_action: ...`, `command_status requires intent_id`)
and that carries no bridge envelope is a provably UNSENT local refusal, not a
transmitted unknown. The stepper stops the task clearly with
`detail=local_unsent:<detail>`, sets no pending intent, and never queries a
fabricated remote target. Any other result without a bridge keeps transport
uncertainty: it is never declared committed or falsely cancelled.

## Known local guards (round3)

The exact pre-send adapter refusals `mutation_busy: ...` and
`invalid_<verb>_args` (plus catalog identifier validation) are also provably
unsent: they stop a new task clearly instead of manufacturing a remote pending
target. A busy refusal leaves the connector's pre-existing unknown-mutation
fence untouched — stopping the new task never clears or rewrites that fence.
Buy/sell catalog identifiers additionally use the real protocol identifier
contract at typed plan creation. Genuine transmitted `unknown` results and
malformed bridge envelopes keep the uncertainty path unchanged.

## Harvest target contract (round4)

`harvest` plant targets now use the real Game Runtime contract: a finite safe
positive number (`int` or integral JSON float) normalized to `int`, so `3.0`
and `3` share one plan fingerprint. Strings, booleans, fractions, zero and
negative IDs are rejected at typed plan creation — no token-to-ID lookup and
no repair of string IDs. `grid_crop` cells require two integral safe numbers,
each normalized to `int`; negative cell coordinates remain legal.
