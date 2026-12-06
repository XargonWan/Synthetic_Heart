Interfaces
==========

Interfaces provide the communication layer between synth and external platforms. Like plugins and Cortex engines, interfaces are completely modular and automatically discovered at runtime. This ensures that platform integrations are decoupled from the core system and can be developed independently.

Interface Architecture
----------------------

All interfaces follow a consistent architecture:

- **Auto-Discovery**: Interfaces are automatically found in the ``interface/`` directory
- **Duck-typed contract**: There is no interface base class. An interface is a plain
  class that provides ``display_name``, ``get_interface_id()``, ``async send_message(payload,
  original_message=None)`` and ``get_supported_actions()``, plus a module-level
  ``initialize_interface()`` function that creates the instance and calls
  ``register_interface``. None of the shipped interfaces subclasses ``AIPluginBase``.
- **Action Providers**: Interfaces can provide actions (sending messages, media, etc.)
- **Security Integration**: Built-in trainer ID validation and rate limiting
- **Platform Abstraction**: Unified message format across different platforms

Available Interfaces
--------------------

**Stable Interfaces** (in ``interface/`` directory):

* ``discord_interface`` – Discord bot integration. Requires ``DISCORD_BOT_TOKEN``.
* ``fluxer_bot`` – the ``official/fluxer`` extension: Fluxer bot integration (self-hostable, Discord-compatible chat) via a native aiohttp REST + WebSocket gateway client. Requires ``FLUXER_TOKEN``. See :doc:`fluxer_interface`.
* ``matrix`` – the ``official/matrix`` extension: Matrix chat bridge (``matrix-nio``, which the extension carries itself). Requires homeserver credentials and a trainer (password or access token). See :doc:`matrix_interface`.
* ``openai_api`` – the ``official/openai_api`` extension: an OpenAI-compatible REST bridge that lets external clients talk to SyntH as if it were an OpenAI endpoint (``/v1/models``, ``/v1/chat/completions``, ``/v1/completions``, SSE streaming).
* ``telegram_bot`` – the ``official/telegram_bot`` extension: Telegram bot interface with media support. Requires ``BOTFATHER_TOKEN`` and trainer ID. (The userbot is ``official/telegram``, see :doc:`telegram_user_interface`.)
* ``telegram`` – the ``official/telegram`` extension: Telegram **user-account** interface (real phone number, MTProto via Telethon, which the extension carries itself) with a WebUI login. Requires ``TELEGRAM_API_ID`` and ``TELEGRAM_API_HASH``. See :doc:`telegram_user_interface`.

Interfaces that can host audio/video calls register a call provider with the central call service; see :doc:`call_service`.

Interfaces that can set their own account picture (``discord_bot``, ``telegram_bot``, ``matrix``, ``fluxer_bot`` and, opt-in, ``telegram``) use the core synth avatar; see :doc:`synth_avatar` for the support matrix.

**Development Interfaces** (in ``interface_dev/`` directory):

* ``cli`` – Local command-line interface for direct interaction (no configuration).
* ``reddit_interface`` – Asynchronous Reddit client for posts, comments, and DMs. Requires Reddit API credentials.
* ``telethon_userbot`` – Legacy Telethon userbot prototype in ``interface_dev/`` (dev only; superseded by the ``telegram`` extension). Telethon is no longer a dependency of the Core, so it only runs if you install Telethon yourself.
* ``webui`` – FastAPI-based web interface for browser access. Configurable host/port.
* ``x_interface`` – Experimental X (Twitter) integration with timeline features. Requires ``X_USERNAME``.

Discord Interface
-----------------

The Discord interface provides full bot integration:

**Setup Steps:**

1. Create an application at `Discord Developer Portal <https://discord.com/developers/applications>`_
2. Add a bot user and copy the token
3. Enable required intents (Message Content Intent, etc.)
4. Generate invite URL with bot scope and permissions
5. Set ``DISCORD_BOT_TOKEN`` in environment variables
6. Start synth - the interface loads automatically

**Features:**

- Real-time message handling
- Media upload/download support
- Thread and channel management
- Role and permission integration

Fluxer Interface
----------------

Fluxer is a self-hostable, Discord-compatible chat platform. The interface ships
a native Python client (aiohttp REST + WebSocket gateway) — no .NET runtime or
``discord.py`` dependency — so it runs inside the slim container image.

**Setup Steps:**

1. Create a bot account on your Fluxer server and copy its token
2. Set ``FLUXER_TOKEN`` (the ``Bot `` prefix is added automatically if omitted)
3. (Self-host only) override ``FLUXER_API_BASE_URL`` / ``FLUXER_GATEWAY_URL`` /
   ``FLUXER_API_VERSION`` to point at your deployment
4. Start synth — the interface loads automatically

**Features:**

- Real-time message handling over the gateway WebSocket with heartbeat,
  automatic reconnect, and session resume
- Text messages in/out and generic file sending
  (``send_file_fluxer_bot``)
- Fully configurable endpoints for self-hosted instances
- Hot reload on token/endpoint changes (no restart)

See :doc:`fluxer_interface` for the full configuration reference.

Telegram Bot Interface
----------------------

The Telegram bot interface offers comprehensive Telegram integration:

**Configuration:**

.. code-block:: bash

   BOTFATHER_TOKEN=your_bot_token
   TRAINER_IDS=telegram_bot:123456789

**Features:**

- Message threading support
- Media handling (photos, documents, voice)
- Inline keyboard and callback support
- Group and private chat handling
- Trainer ID security validation
- Wake/Sleep attention mode (commands ``/wake`` ``/awake`` ``/sleep`` ``/status``)
    - **Default**: awake (listens to all messages in the chat)
    - ``/sleep``: switches to mention/reply-only handling for that chat
    - ``/wake`` / ``/awake``: restores awake behavior
    - ``/status``: shows the current mode
    - ``CHAT_SLEEP_COMMANDS`` / ``CHAT_WAKE_COMMANDS``: configurable comma-separated phrases that can act as chat-level sleep/wake triggers (set via WebUI).

Reddit Interface
----------------

The Reddit interface enables social media integration:

**Required Credentials:**

.. code-block:: bash

   REDDIT_CLIENT_ID=your_client_id
   REDDIT_CLIENT_SECRET=your_client_secret
   REDDIT_USERNAME=your_username
   REDDIT_PASSWORD=your_password
   REDDIT_USER_AGENT=synthFreedomProject/1.0

**Capabilities:**

- Post creation and commenting
- Direct message handling
- Subreddit monitoring
- User interaction tracking

Web UI Interface
----------------

The web interface provides browser-based access:

**Configuration:**

.. code-block:: bash

    SYNTH_WEBUI_HOST=0.0.0.0
    SYNTH_WEBUI_HTTP_PORT=8001
    SYNTH_WEBUI_HTTPS_PORT=8000

See also: :doc:`compose_env_vars` for a complete list of Compose variables, defaults and recommendations.

**Features:**

- Modern web interface
- Real-time chat updates
- File upload support
- Responsive design

**Extended API Endpoints**

The Web UI exposes additional endpoints used by external integrations such as
Mate-Engine:

- ``GET /api/animation_state`` – Current centralized animation state
- ``POST /api/animation_state`` – Request a centralized animation state change. Body: ``{state, session_id?, loop?, context_id?, source?}``
- ``POST /api/animations/upload`` – Temporary animation upload (FBX/VRMA)
- ``GET /api/animations/uploads`` – List temporary animation uploads
- ``DELETE /api/animations/uploads/{upload_id}`` – Remove a temporary upload
- ``POST /api/animations/promote`` – Promote a temporary upload into a skin
- ``GET /api/about`` – About summary payload (uptime, sessions, system info)
- ``GET /api/prompt_override`` – Interface prompt injection/override hints
- ``POST /api/integrations/messages`` – Generic integration message endpoint. Body: ``{source, type, payload, metadata}``. ``type=chat`` is forwarded to the message chain; other types are stored for retrieval.
- ``GET /api/integrations/outbox?source=<source>`` – Retrieve queued messages for a given integration source (clears the queue on read). Use ``source=mate`` for Mate Engine clients.

Plugins
-------

The WebUI itself carries what Mate Engine needs; there is no plugin for it (the in-tree ``mate_engine`` plugin was removed, see :doc:`plugin_platform/removed_code`):

- The model sends a message to the Mate outbox with the ``message_integration`` action (``source`` ``mate``; ``message_mate_engine`` is the legacy alias).
- Promoting a temporary upload into a skin is the ``POST /api/animations/promote`` endpoint above, an operator action: it needs ``SYNTH_MATEENGINE_PROMOTE_ENABLED=1`` (default: disabled) and is no longer an action the model can call.

**Mate Engine Flags**

- ``SYNTH_MATEENGINE_UPLOAD_TTL_DAYS`` – Days before temporary uploads are removed (default: 7)
- ``SYNTH_MATEENGINE_UPLOAD_CLEANUP_INTERVAL_S`` – Cleanup interval in seconds (default: 3600)
- ``SYNTH_MATEENGINE_PROMOTE_ENABLED`` – Set to ``1`` to allow promotion of uploads

OpenAI-Compatible Server
------------------------

The **OpenAI-compatible API** (``official/openai_api``) exposes Synthetic Heart through a standard OpenAI-style HTTP surface, so any tool that can talk to an OpenAI endpoint can point at SyntH and receive the responses generated by your active persona. It is an extension: it runs in its own process and reaches the Core only through the extension gateway.

**What it does**

- Serves ``/v1/models``, ``/v1/models/{id}``, ``/v1/chat/completions`` and ``/v1/completions``; with ``"stream": true`` the answer is standard server-sent events ending in ``data: [DONE]``.
- Exposes the synth as one model named after it, whose ``capabilities`` are the union of what its engines provide.
- Turns each request into a turn of the synth message chain (``interfaces.inbound`` with ``wait_reply``), letting the currently loaded Cortex engine drive the reply. A turn the agent lane runs detached answers the waiting request when its text is delivered.

**Configuration** (the extension's settings in the WebUI)

.. code-block:: text

   OPENAI_API_PORT=11435      # TCP port (publish it in docker-compose: OPENAI_API_SERVER_PORT)
   OPENAI_API_HOST=           # empty: 0.0.0.0 in a container, 127.0.0.1 otherwise
   OPENAI_API_TOKEN=          # when set, clients must send "Authorization: Bearer <key>"
   OPENAI_API_MAX_HISTORY=20  # earlier messages of a request used to build the prompt
   OPENAI_API_TIMEOUT=0       # seconds a request waits for the answer (0: up to 15 minutes)

**Usage**

1. Install and switch on the extension (Plugins > Catalog), or let the first start install it.
2. Point an OpenAI-compatible client at your synth instance:

   .. code-block:: bash

      curl http://<synth-host>:11435/v1/chat/completions \
        -H "Content-Type: application/json" \
        -d '{"messages": [{"role": "user", "content": "Hello!"}]}'

3. The API is stateless: send the whole conversation in ``messages`` every time. A stable ``conversation`` (or ``session``/``user``) value keeps the conversation's identity on the synth side; one request per conversation may be in flight (``409`` otherwise).

Because the server streams responses as soon as the persona produces them, end users get the familiar chat experience while benefiting from SyntH's plugin ecosystem, persona memory, and dispatcher logic.

Interface Registration System
-----------------------------

Interfaces are automatically discovered and integrated:

1. **Directory Scanning**: Core scans ``interface/`` for Python modules
2. **Class Discovery**: Files checked for ``INTERFACE_CLASS`` or ``PLUGIN_CLASS``
3. **Registration**: Interfaces register with the interface registry
4. **Capability Indexing**: Supported actions and features are cataloged
5. **Security Setup**: Trainer IDs configured from environment variables

Developing Interfaces
---------------------

Creating a new interface requires implementing the interface contract:

.. code-block:: python

   from core.core_initializer import register_interface

   class MyInterface:
       # Required: a non-empty string, or register_interface raises ValueError.
       display_name = "My Interface"

       # Declarative "must-have" configuration. The loader checks these keys
       # before activating the interface (see "Required Configuration" below).
       required_config_vars = ["MYINTERFACE_TOKEN"]

       @staticmethod
       def get_interface_id() -> str:
           """Return unique interface identifier."""
           return "myinterface"

       @staticmethod
       def get_supported_action_types() -> list[str]:
           """Return action types this interface supports."""
           return ["message"]

       @staticmethod
       def get_supported_actions() -> dict:
           """Return action schemas using the optimized format."""
           return {
               "message_myinterface": {
                   "schema": {
                       "type": "object",
                       "properties": {
                           "text": {
                               "type": "string",
                               "description": "Message content to send"
                           },
                           "interface_path": {
                               "type": "string",
                               "description": "Hierarchical interface path (e.g., 'telegram_bot/chat_id/thread_id')"
                           },
                           "media": {
                               "type": "string",
                               "description": "Optional media attachment URL"
                           }
                       },
                       "required": ["text", "target"]
                   },
                   "brief": "Send a message via MyInterface",
                   "examples": {
                       "description": "Send a message through MyInterface with optional media attachment.",
                       "instructions": {
                           "when_to_use": "Use to communicate through MyInterface channels or direct messages.",
                           "common_pitfalls": [
                               "Ensure target exists and is accessible",
                               "Media URLs must be publicly accessible"
                           ]
                       },
                       "examples": [
                           {
                               "scenario": "Send text message",
                               "payload": {
                                   "text": "Hello world!",
                                   "interface_path": "myinterface/channel1"
                               }
                           },
                           {
                               "scenario": "Send message with media",
                               "payload": {
                                   "text": "Check this out",
                                   "interface_path": "myinterface/user123",
                                   "media": "https://example.com/image.jpg"
                               }
                           }
                       ]
                   }
               }
           }

       def get_prompt_instructions(self, action_name: str) -> dict:
           """Provide LLM instructions for interface actions."""
           if action_name == "message_myinterface":
               return {
                   "description": "Send a message through MyInterface.",
                   "payload": {
                       "text": {"type": "string", "description": "Message content"},
                       "interface_path": {"type": "string", "description": "Hierarchical interface path (e.g., 'myinterface/channel1')"},
                       "media": {"type": "string", "description": "Optional media URL"}
                   }
               }
           return {}

       def validate_payload(self, action_type: str, payload: dict) -> list[str]:
           """Validate action payloads."""
           errors = []
           if action_type == "message_myinterface":
               if "text" not in payload:
                   errors.append("payload.text is required")
               if "interface_path" not in payload:
                   errors.append("payload.interface_path is required")
           return errors

       async def send_message(self, payload: dict, original_message=None) -> bool:
           """Required: deliver an outbound message built by the action parser."""
           ...

       async def start(self):
           """Optional: called by the core when interfaces are started."""
           # Start your platform connection here
           await self.connect_to_platform()

       async def connect_to_platform(self):
           """Platform-specific connection logic."""
           # Implement platform connection
           pass

   my_interface: MyInterface | None = None

   def initialize_interface() -> None:
       """Required: called by the core after configuration is loaded from the DB.

       The loader (``CoreInitializer._initialize_interface_instances``) calls this
       function on every interface module and ignores its return value. A module
       without it is skipped.
       """
       global my_interface
       my_interface = MyInterface()
       register_interface("myinterface", my_interface)

   # Inbound messages are handed to the message queue, never straight to the
   # LLM: build an interface path and call core.message_queue.enqueue(...).
   # See interface_path.rst and the telegram_bot interface for a full example.

Required Configuration (``required_config_vars``)
-------------------------------------------------

Most interfaces are useless without at least one secret (a bot token, an access
token, credentials, …). Rather than letting an interface half-start and flood
the LLM prompt with actions it can never actually perform, an interface simply
**declares** which config keys are indispensable and lets the **loader** enforce
them. The interface performs *no gating itself* — it only declares intent.

**How to declare**

Add a ``required_config_vars`` class attribute — an iterable of config-registry
keys. Each entry can be one of two forms:

* a **plain string** — that key must be present (AND semantics), or
* a **tuple / list** — an *OR group*: at least one member must be present.

.. code-block:: python

   class MyInterface:
       # AND: every plain-string key is mandatory.
       # OR: the tuple is satisfied if *any* of its members is set.
       required_config_vars = [
           "MYINTERFACE_USER",                        # required outright
           ("MYINTERFACE_PASSWORD", "MYINTERFACE_TOKEN"),  # need one of the two
       ]

**How the loader enforces it**

At registration time ``core_initializer`` calls
``_missing_required_config_vars(interface_instance)``, which resolves every
declared key through ``config_registry.get_value(...)``. A value that is
``None`` or an empty/whitespace string counts as **missing**. Then:

* **All present** → the interface is loaded normally and its actions become
  available to the LLM.
* **Something missing** → the interface is **not loaded**: it is *not* added to
  ``active_interfaces`` and **none of its actions are registered**, so they never
  reach the prompt. The component is still tracked and marked ``FAILED`` with a
  reason like ``Missing required configuration: MYINTERFACE_USER,
  MYINTERFACE_PASSWORD or MYINTERFACE_TOKEN`` — this shows up as a **red LED** in
  the WebUI *Interfaces* section (the interface stays visible, it is not hidden).

Because the gate runs in the loader, the interface constructor is free to behave
as usual (for example ``is_enabled`` may still default to ``True``) — the
must-have check is orthogonal to the interface's own enable/disable logic. The
action parser additionally filters both action-collection passes by
``core_initializer.active_interfaces``, so an interface that failed the gate can
never leak schemas into the prompt.

**Real examples in the tree**

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Interface
     - ``required_config_vars``
   * - Telegram (extension ``official/telegram_bot``, ``[config.BOTFATHER_TOKEN]`` ``required = true``)
     - ``["BOTFATHER_TOKEN"]``
   * - Discord (``interface/discord_interface.py``)
     - ``["DISCORD_BOT_TOKEN"]``
   * - Fluxer (extension ``official/fluxer``, ``[config.FLUXER_TOKEN]`` ``required = true``)
     - ``["FLUXER_TOKEN"]``
   * - Matrix (extension ``official/matrix``, ``[config.MATRIX_USER]`` ``required = true``)
     - ``["MATRIX_USER", ("MATRIX_PASSWORD", "MATRIX_ACCESS_TOKEN")]``

Matrix shows the mixed AND + OR case: it needs its MXID (``MATRIX_USER``) **and**
either a password **or** an access token to log in. The homeserver key is *not*
listed because it ships with a non-empty default and is therefore always
"present".

**Guidelines**

* Declare only what is genuinely *indispensable* to operate — do not over-gate.
  Keys that have a sensible non-empty default do not belong here (they always
  resolve as present).
* Prefer an OR group over duplicating logic when a platform accepts alternative
  credentials (password *or* token).
* Omit the attribute entirely (or set it to an empty list) for interfaces that
  need no secrets — e.g. the local CLI. Such interfaces are never gated.

Interface Actions
-----------------

Interfaces can provide actions that LLMs can invoke. All chat interfaces expose
a single unified **``send_message``** action (schema owned by
``core/message_registry.py``) — never per-interface ``message_*`` /
``send_file_*`` / ``audio_*`` names:

**Message Sending:**

.. code-block:: json

   {
     "type": "send_message",
     "payload": {
       "text": "Hello from synth!",
       "media": ["/app/data/photo.png"],
       "interface_path": "telegram_bot/123456789/2"
     }
   }

At least one of ``text``/``media`` is required (OR-validated via the
``one_of_groups`` extension on ``ValidationRule``). ``interface_path`` is
optional when replying to an incoming message (the origin conversation is the
fallback) and required for spontaneous sends. Optional ``send_as_voice``
(TTS voice note) and ``reply_to`` (unified reply id) are honoured where the
interface supports them; unsupported features are dropped with a log warning
and reported back to the model as structured ``capability_drops`` so it can
acknowledge the limitation in its own words.

**New interface checklist:**

* implement ``async send_message(payload, original_message=None)`` accepting
  the unified payload above;
* expose ``send_message`` from ``get_supported_actions()`` via
  ``message_registry.get_send_message_schema()``;
* declare capabilities via ``get_capabilities()`` (or rely on method presence,
  see ``core/interface_capabilities.py``);
* never emit per-interface action names.

Security and Validation
-----------------------

**Trainer ID Validation:**

Interfaces validate that sensitive operations come from authorized users:

.. code-block:: bash

   TRAINER_IDS=telegram_bot:123456789,discord_interface:987654321

**Rate Limiting:**

Built-in rate limiting prevents abuse:

- Per-user rate limits
- Burst protection
- Platform-specific constraints

**Input Validation:**

All inputs are validated before processing:

- Payload schema validation
- Type checking
- Content filtering

Best Practices
--------------

**Action Schema Design**
    Use the new three-tier action format for optimal prompt efficiency. See :doc:`action_schema_format` for details.

**Error Handling**
    Implement comprehensive error handling with user feedback.

**Async Operations**
    Use async methods for all I/O operations.

**Security First**
    Always validate trainer permissions for sensitive actions.

**Platform Limits**
    Respect platform rate limits and content policies.

**Documentation**
    Provide clear action schemas and examples in the ``examples`` tier.

For complete implementations, examine the extensions in ``<plugins repo>/extensions/`` (``telegram_bot``, ``fluxer``, ``openai_api``) and :doc:`plugin_platform/extension_developer_guide`, or ``interface/discord_interface.py`` for an interface that still ships in the Core.


Typing and recording status
---------------------------

While the synth generates a reply, records a voice note or sends a file, an
interface can show it in the chat ("typing…", "recording a voice message…",
"sending a file…"). It is optional and structural: implement

.. code-block:: python

   async def send_activity(self, interface_path: str, kind: str) -> None: ...

``kind`` is ``typing``, ``record_audio``, ``upload_audio`` or ``upload_file``
(``core.chat_activity.KIND_*``); use the nearest wording the platform has.
``core.chat_activity`` repeats the pulse every four seconds, because chat clients
drop the indicator after about five, and stops it by itself after repeated
failures or four minutes.

* ``core.message_queue`` starts "typing" when generation begins and stops it when
  the turn ends.
* ``core.action_parser`` switches it to "recording" while a ``tts_speak`` action
  runs and to "sending a file" for a message with ``media``, and stops it as soon
  as something has been delivered (the client has just cleared it).

Implemented by ``telegram`` (Telethon ``SetTypingRequest``, including forum
topics), ``telegram_bot`` (``sendChatAction``), ``discord_bot`` (typing only) and
``matrix`` (typing only). Turn it off with ``CHAT_ACTIVITY_ENABLED``.
