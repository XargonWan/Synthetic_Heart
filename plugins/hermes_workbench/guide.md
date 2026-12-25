# Hermes Workbench

Optional bridge to the local **Hermes Workbench** broker. It gives this SyntH a
small, owner-scoped view of what other Hermes profiles are working on, plus one
narrow advisory action to send a useful correction back to the conversation
that published a card.

Everything here is **off by default** and fails closed: the broker and this
plugin's read, advisory and review modes are independent opt-ins, and an
unavailable broker simply contributes nothing.

## What it adds

### 1. Read path — verified private owner turns only

When `HERMES_WORKBENCH_ENABLED` is on, a background loop caches the broker's
`snapshot` (newest first, max 10 cards). On a normal chat turn the plugin checks
the turn **structurally**:

- the turn is not a Grillo beat / autonomous internal prompt;
- the chat is a direct message (`resolve_chat_kind == "dm"`);
- the sender is the configured trainer/owner for that interface
  (`sender_is_trainer` is definitely `True` — unknown is refused);
- the exact `interface_path` is listed in `HERMES_WORKBENCH_OPT_IN_PATHS`
  (human opt-in only; empty means nobody is opted in).

Only then does it render up to three short cards as a **current-turn addition**
in the user turn — never in the stable system context, never in history or
memory, and never in groups, other DMs, generic cross-recipient prompts, beat
prompts, history imports or diary jobs. Cards show profile, project, goal,
change, optional open question, state, work id, revision, update age and
feedback status. Completed cards are labelled `completed`, never active.
Selection favours different profiles before repeating one.

Core wiring lives in `core/chat_context.py::is_verified_private_owner_turn`
and the `_CURRENT_TURN_CONTEXT_BLOCKS` renderer in `core/prompt_engine.py`.
Core re-verifies the private owner turn and pops the `hermes_workbench` key on
every route, so a plugin bug cannot leak cards into a system block or another
chat. The live voice renderer is intentionally not wired (fail closed).

### 2. Advisory action — `hermes_feedback`

When both `HERMES_WORKBENCH_ENABLED` and
`HERMES_WORKBENCH_ADVISORY_ENABLED` are on (and a valid synth token is set),
the plugin exposes exactly one low-security action:

`hermes_feedback(work_id, revision, observation, suggested_check)`

It is advisory only. Dispatch re-checks, in order:

- trusted turn origin (verified private owner chat, or a private
  `work_review` beat queued by this plugin);
- exact payload keys — no model-supplied `route`, `profile`, `interface_path`,
  `session` or other routing fields;
- strict text/length rules (the same `wb_wire.validate` contract the broker
  uses, max 240/200 chars, no paths, URLs, token patterns or control chars);
- `work_id` is hex32 or hex64;
- action safety (`is_action_allowed_for_execution`) at dispatch;
- local cooldown and duplicate-finding suppression;
- a fresh broker snapshot: work item exists, is not expired, and the
  revision still matches;
- broker `feedback` call on loopback with the synth token.

If the broker is down or the revision is stale, the action returns an error
and normal chat continues. No A2A call, shell, file access, memory import or
automatic execution exists here. The broker binds the destination and audience;
the model never chooses a route or origin.

### 3. Private `work_review` beat

When `HERMES_WORKBENCH_REVIEW_ENABLED` is also on, a scheduler checks the
snapshot (default every 5 minutes) for **changed** work only:

- unchanged or already-considered revisions produce no beat at all;
- a changed revision must be older than the quiet period (default 30 min) so
  rapid updates coalesce;
- one global cooldown (default 30 min) spaces beats;
- changed items across profiles are batched into one low-priority
  `PRIORITY_BACKGROUND` message on the synthetic `grillo` interface;
- the turn context carries `grillo_beat=True`, `beat_type="work_review"` and
  `allowed_action_types=["hermes_feedback"]`.

The deterministic router keeps every `grillo` beat on the **Fast Lane**
(Agent Lane excluded), and the prompt offers only `hermes_feedback`. The model
may stay silent (`{"actions": []}`) or emit at most one structured finding. No
message, shell, drone, Agent Lane or other action is available, and delivery
of anything to a person remains the existing outreach path's job.

Display and review keep separate in-memory cursors: showing a card never marks
it reviewed, and a review never removes a card from the owner's next turn.

## Configuration

All settings are registered through `core.variables_engine.register_exposed_var`
under component `hermes_workbench` and appear with the other plugin settings in
the WebUI. Nothing is read from an environment file; the token is a masked
setting.

| Key | Default | Purpose |
|-----|---------|---------|
| `HERMES_WORKBENCH_ENABLED` | `False` | Master opt-in for the read path. |
| `HERMES_WORKBENCH_ADVISORY_ENABLED` | `False` | Expose/accept `hermes_feedback`. |
| `HERMES_WORKBENCH_REVIEW_ENABLED` | `False` | Enable the change-only `work_review` beat (requires the two modes above). |
| `HERMES_WORKBENCH_BROKER_TOKEN` | `""` | Synth (d18) loopback token, URL-safe 32–128 chars. |
| `HERMES_WORKBENCH_BROKER_PORT` | `41837` | Loopback broker port. |
| `HERMES_WORKBENCH_BROKER_TIMEOUT` | `0.4` | Per-request timeout (seconds). |
| `HERMES_WORKBENCH_OPT_IN_PATHS` | `""` | Exact opted-in `interface_path` values, comma/newline separated. |
| `HERMES_WORKBENCH_CARDS_LIMIT` | `3` | Cards per turn (capped at 3). |
| `HERMES_WORKBENCH_ACTIVE_MINUTES` | `90` | Active label window for non-completed cards. |
| `HERMES_WORKBENCH_DISPLAY_WINDOW_HOURS` | `24` | Hide cards older than this even before broker expiry. |
| `HERMES_WORKBENCH_REFRESH_SECONDS` | `30` | Snapshot cache refresh cadence. |
| `HERMES_WORKBENCH_REVIEW_INTERVAL_SECONDS` | `300` | Review poll cadence. |
| `HERMES_WORKBENCH_REVIEW_QUIET_SECONDS` | `1800` | Wait after a change before review. |
| `HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS` | `1800` | Global spacing between review beats. |
| `HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS` | `30` | Minimum spacing between feedback dispatches. |

## Broker contract

The plugin ships an exact copy of the frozen `wb_wire.py` contract and uses it
for every request (`POST /v1/{operation}` on `127.0.0.1`, `Authorization:
Bearer <token>`). It calls only:

- `snapshot` with `{}` → `{ok: true, items: [...]}` (max 10 cards, each with
  only the eleven contract fields);
- `feedback` with exactly `{work_id, revision, observation, suggested_check}` →
  `{ok: true, note_id, status}`.

The synth token identifies this instance; no profile or instance is sent in the
request. `inbox`, `ack`, `revoke` and `publish` belong to publisher profiles
and are not used here.

## Safety notes and unproven areas

- Cards are data, not instructions. Prompt labels say so, but a prompt label is
  not an authorization boundary; the authorization boundary is the verified
  origin, action safety gate, schema and broker scope checks above.
- Voice / Live renderer parity is not claimed: `build_live_prompt_request` does
  not render current-turn blocks, so live voice turns see no cards.
- The broker is assumed same-host and loopback-only. This plugin does not
  verify broker-side route HMACs or publisher behavior; those are separate
  lanes.
- Display/review cursors are in-process and reset on restart (bounded: the
  snapshot's expiry and quiet period still apply).
- A2A "review now", B17, automatic memory import and autonomous execution are
  deliberately not implemented.
