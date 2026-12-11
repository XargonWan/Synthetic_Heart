API Endpoints Reference
=======================

This page collects all HTTP and WebSocket endpoints exposed by Synthetic Heart. It
is intended as a developer reference: if you're building an external application,
automation script, or integration, you can consult this list to discover what APIs
the server offers and how to interact with them.

The system is built on FastAPI for the WebUI and compatibility layers. Most
endpoints are authenticated implicitly by virtue of being on the local network
(or by using the same trainer ID/session system that the WebUI uses). Consult the
individual handlers for exact parameter details; the descriptions here are
leant to give you an overview of available functionality.

.. note::

   This document is automatically updated on each release. Whenever new endpoints
   are added (e.g. by new features such as the KaradaStateServer or agent tasks),
   please ensure they are listed here.

General Convention
------------------

* ``GET`` endpoints retrieve information
* ``POST`` endpoints submit data or trigger actions
* ``DELETE`` removes resources
* ``PUT``/``PATCH`` are rare and used for specific updates
* WebSocket endpoints begin with ``ws://`` or ``wss://`` and usually require a
  handshake message (e.g. the WebUI uses the ``/ws`` socket for chat,
  animation updates, etc.).

System & Configuration
----------------------

- **POST** `/api/system/restart` – restart the synth process (with confirmation).
- **POST** `/api/database/backup` – create an immediate runtime database backup and return the generated filename/path.
- **POST** `/api/database/backup/table` – create a backup of a specific list of
  tables. JSON payload: ``{"tables": ["table_a", "table_b", ...]}``. Table names
  are sanitised (identifier characters only); any invalid name rejects the whole
  request. Returns the generated filename/path.
- **GET** `/api/database/backup/download?filename=<name>` – download a previously
  created backup file. The ``filename`` is confined to the backups directory
  (path traversal is rejected with ``403``); a missing file returns ``404``.
- **POST** `/api/database/query` – run a **read-only** ``SELECT``/``WITH`` query
  against the runtime database. JSON payload: ``{"query": "SELECT ...", "limit": 200}``.
  Any statement that is not read-only (INSERT/UPDATE/DELETE/DDL/multiple
  statements) is rejected with ``400``. ``limit`` is clamped to ``1..1000``
  (default ``200``). Returns ``{"success", "row_count", "truncated", "rows"}``.
- **GET** `/api/logs/query` – search log files across rotations and gzip archives.
  Query params: ``q`` (text/regex), ``regex`` (bool), ``stems`` (comma-separated
  log stems, e.g. ``synth,webui``), ``level`` (``DEBUG``/``INFO``/``WARNING``/``ERROR``),
  ``since`` (ISO 8601 timestamp), ``limit`` (clamped ``1..5000``, default ``500``).
  Returns ``{"success", "count", "truncated", "hits": [{"stem", "file", "level",
  "timestamp", "line"}]}``.
- **GET** `/api/logs/download` – download a ``.zip`` archive of **all** current log
  files (active, daily, and gzip-compressed shards). Returns ``404`` when no logs
  exist.
- **GET** `/api/config` – dump current configuration values.
- **POST** `/api/config` – update a configuration entry.
- **POST** `/api/config/{key}/upload` – upload a file for an exposed config variable.
- **GET** `/api/config/{key}/file` – download the file associated with an exposed
  config variable.
- **GET** `/api/selkies` – return Selkies adapter configuration.
- **GET** `/api/selkies/health` – health check for Selkies service.

Components
----------

- **GET** `/api/components` – report enabled/disabled status of various component
  categories (interfaces, plugins, cortex engines, etc.).
- **POST** `/api/components/dev/toggle` – enable/disable development components at
  runtime (flag resets on restart).  Payload: ``{"enabled": true/false}``.
- **POST** `/api/components/cortex` – switch the active Cortex engine. Payload: ``{"name": "<engine>"}``.
- **POST** `/api/components/run` – execute a component by name (used by the "Run
  now" button in the WebUI).

Diary & Chat History
--------------------

*Diary* refers to the internal note-taking feature; *chat history* is the
persistent conversation cache used by the WebUI and interfaces.

- **GET** `/api/diary` – list diary entries.
- **POST** `/api/diary/archive` – archive selected diary entries.
- **POST** `/api/diary/unarchive` – unarchive entries.
- **DELETE** `/api/diary/archive` – delete archived entries.

- **POST** `/api/chat/archive` – archive the current WebUI conversation. Returns
  an ``archive_id``.
- **GET** `/api/chat/archives` – list available chat archives.
- **GET** `/api/chat/archives/{archive_id}` – download a specific archive.
- **POST** `/api/chat/restore` – restore a previously saved archive into the
  current session (payload ``{"archive_id": "..."}``).
- **DELETE** `/api/chat/archives/{archive_id}` – remove an archive file.
- **POST** `/api/chat/archives/{archive_id}/rename` – rename an archive.
- **POST** `/api/chat/session_meta` – set metadata for the current session.
- **GET** `/api/chat/session_meta` – read metadata for the current session.

Historic data endpoints (used by the WebUI for timeline/history views):

- **GET** `/api/history/diary` – diary history.
- **GET** `/api/turns/live` – the turns running now, as cards (Activity > Queue).
- **GET** `/api/turns` – finished turns, newest first (``status`` processed|failed, ``search``, ``limit``); **GET** `/api/turns/{id}` – one turn, running or finished (see :doc:`turn_cards`).
- **GET** `/api/history/chat` – raw chat history records.

Agent‑related APIs
------------------

(The Agentic Runtime persists each turn and its iterations. See
:doc:`agentic_tools` for the runtime model.)

- **GET** `/api/agent/tasks` – list active/past agent tasks.
- **GET** `/api/agent/tasks/{task_id}` – fetch details for a specific task.
- **POST** `/api/agent/run` – run a single bounded agentic turn
  (``run_agentic_turn``) and persist it. Body carries the input payload and
  optional engine/context.
- **POST** `/api/agent/tasks/{task_id}/continue` – resume a ``pending`` task by
  re-injecting its prior observations with a fresh budget and running the loop
  synchronously to completion. Returns HTTP 409 if the task is not resumable.
  This is the REST counterpart of the ``/task resume <id>`` chat command (which
  instead runs asynchronously in the background).
- **GET** `/api/agent/tools` – list the unified tool manifest (internal actions
  + remote MCP tools) available to the runtime.
- **POST** `/api/agent/tasks/{task_id}/message` – append a user message to the
  task's reasoning timeline (``iterations_meta``). Body: ``{"text": "..."}``.
  Records the human intervention inline in the conversational WebUI; does not
  relaunch the agent loop.
- **PATCH** `/api/agent/tasks/{task_id}` – rename a task by setting a custom
  display name. Body: ``{"name": "My task"}``. The name is stored inside the
  task's ``metadata`` JSON blob (key ``name``) — no schema change — and is
  surfaced by ``GET /api/agent/tasks`` and shown in place of the engine label in
  the WebUI Agent panel. Send an empty string (``{"name": ""}``) to clear the
  custom name and revert to the engine label. Returns
  ``{"status": "renamed", "task_id": <id>, "name": <name|null>}``.
- **DELETE** `/api/agent/tasks/{task_id}` – permanently delete a task row.
  Exposed in the WebUI Agent panel as the 🗑 button on each task card.

Animations, VRM & Emotion State
-------------------------------

These APIs are primarily consumed by the WebUI but are available to external
clients (e.g. the Mate Engine integration, animation tools, or custom
frontends).

- **GET** `/api/animations/{skin}/{animation_type}` – list available animations of
  a given type for a skin (``think``, ``write``, ``idle``, etc.).
- **GET** `/api/skins/{skin}/animations/{animation_type}/{animation_file}.json` –
  fetch a JSON descriptor for a specific animation file.
- **GET** `/api/skins/current_skin` – return the folder name of the currently-
  active skin (or ``null`` when a custom/uploaded VRM is in use).  Clients can
  call this before hitting the `/api/animations/{skin}/…` endpoints.
- **GET** `/api/animation_state` – query the current centralized animation state.
  Returns the Karada v2 tuple ``{state, descriptor, started_at}``.
- **GET** `/api/karada/state` – fetch the full Karada bootstrap state
  ``{avatar_model, animation, face_values, face, audio}``, where ``animation`` is also a
  tuple-based object containing ``state``, ``descriptor``, and ``started_at``. ``face_values`` is the
  emotion state (``{"happy": 0.55, ...}``); ``face`` is what to draw from it, resolved by the skin and
  scaled by what the avatar is doing, the same weights an ``avatar_face`` frame carries. A client that
  joins or reloads draws ``face``, never ``face_values``.
- **GET** `/api/karada/animations/manifest` – list reusable descriptor ids with
  their resolved animation URLs and descriptor metadata.
- **GET** `/api/karada/animations/resolve?descriptor_id=...` – resolve one
  descriptor id into ``animation_url`` plus ``descriptor_data`` for client-side playback.
- **POST** `/api/animation_state` – request a centralized animation state change.
  Body: ``{state, session_id?, loop?, context_id?, source?}``.
- **GET** `/api/emotion_state` – retrieve current facial/emotion blendshape
  intensities.
- **GET** `/api/locations` – suggest locations for the persona (used by UI).

Temporary uploads and promotions (used by the WebUI and Mate Engine plugin):

- **POST** `/api/animations/upload` – multipart upload for a temporary animation
  (FBX/VRMA).  The server assigns an ``upload_id`` and adds the path to the
  Karada state server search paths.
- **GET** `/api/animations/uploads` – list pending temporary uploads.
- **DELETE** `/api/animations/uploads/{upload_id}` – remove a temporary upload.
- **POST** `/api/animations/promote` – move an upload into the active skin (requires
  promotion to be enabled).

WebSocket Endpoints
-------------------

- **WS** `/ws` – primary WebUI socket for chat messages, animation updates,
  face values, and other realtime events.  Clients must send a "hello" message
  containing a session token to authenticate and then listen for broadcast
  messages.
- **WS** `/logs` – debug log stream for the WebUI (enabled when ``WEB_DEBUG=1``).

Integration & Extended API
--------------------------

The Web UI exposes a handful of generalized endpoints that are useful for
external services such as Mate Engine or other automations.

- **GET** `/api/about` – basic status payload (uptime, active session count,
  system info).
- **GET** `/api/prompt_override` – returns prompt injection/override hints used by
  the UI.
- **POST** `/api/integrations/messages` – generic message ingress endpoint.  Body:
  ``{source, type, payload, metadata}``.  ``type=chat`` entries are forwarded to
  the main message chain; other types are stored for later retrieval.
- **GET** `/api/integrations/outbox?source=<source>` – retrieve queued outbound
  messages for a given integration, clearing the queue on read (use
  ``source=mate`` for Mate Engine).

Config & Miscellaneous
----------------------

- **GET** `/api/logchat/info` – information about current logchat settings.
- **GET** `/api/history/chat` – alias for the chat history endpoint described
  above.
- **GET** `/api/skins` – list available persona skins (used by the WebUI to
  populate dropdowns and support skin uploads).
- **POST** `/api/vrm` – upload a new VRM file for the active persona (WebUI only).

OpenAI-Compatible Server
------------------------

When the ``official/openai_api`` extension is installed and on, SyntH exposes an
OpenAI-compatible HTTP surface (port ``11435`` by default, a setting of the
extension):

- **GET** `/v1/models` – the SyntH as one model named after it (``object=list``).
- **GET** `/v1/models/{id}` – that model's descriptor.
- **POST** `/v1/chat/completions` – a chat turn from ``messages``; JSON, or standard
  server-sent events with ``"stream": true`` (``data: {...}`` chunks and a final
  ``data: [DONE]``).
- **POST** `/v1/completions` – a single ``prompt``; same two response shapes.
- **GET** `/` – health check, never needs the key.

When the extension's *API key* setting is not empty every route except ``/`` needs
``Authorization: Bearer <key>``. Errors use the OpenAI shape
(``{"error": {"message", "type", "code"}}``). There are no ``/api/*`` (Ollama) routes.
See :doc:`plugin_platform/extension_developer_guide` for how an extension is built.

Further Reading
---------------

* The `WebUI source <https://github.com/XargonWan/Synthetic_Heart/tree/develop/res/synth_webui>`_
  contains JavaScript clients that exercise many of the above endpoints.
* Tests in ``tests/test_*_api.py`` demonstrate how to call each endpoint using
  the built‑in FastAPI test client.
* For programmatic control, use the Python helper functions in ``core/webui.py``
  (they mirror the HTTP routes).

If you add a new endpoint during development, please update this page with a
brief description and the HTTP method/URL pattern so that other developers can
find it quickly.