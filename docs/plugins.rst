Plugins
=======

.. image:: res/plugins.png
    :alt: synth plugin architecture diagram
    :width: 600px
    :align: center


Extensions are the primary mechanism for extending synth's capabilities. Unlike traditional systems where functionality is hardcoded, synth is **fully pluggable**: the Core stays small and everything else (interfaces, engines, renderers, game adapters, integrations) is an extension installed from a repository, the official one or the community's on `mod.io <https://mod.io/g/synthetic-heart>`_. See :doc:`extensions` for repositories, compatibility and mod.io, and :doc:`plugin_platform/extension_developer_guide` to write one.

The plugins described below are the ones that are still part of the Core (``plugins/`` directory); their architecture is:

Plugin Architecture
-------------------

All Core plugins follow a consistent architecture:

- **Auto-Discovery**: Plugins are automatically found in the ``plugins/`` directory
- **Self-Registration**: Each plugin registers itself with the core system
- **Action-Based**: Plugins provide actions that can be invoked by LLM-generated JSON
- **Schema-Driven**: Actions are defined with clear schemas including required/optional fields
- **Validation**: All actions are validated before execution

Extensions do not use auto-discovery of Python modules: they are packages with a ``synth-extension.toml`` manifest, run in their own process and use only the public Core API.

Available Action Plugins
------------------------

**Stable Plugins** (in ``plugins/`` directory):

* ``ai_diary`` – Personal memory system for synth. Records conversations, thoughts, and emotions. See :doc:`ai_diary_personal_memory` for details.
* ``bio_manager`` – Manage persistent user biographies. Uses database settings ``DB_HOST``, ``DB_USER``, ``DB_PASS`` and ``DB_NAME``.
* ``radio_host`` – AI radio DJ, now an extension (``official/radio_host``). Monitors an AzuraCast station, generates spoken transitions between songs using Synth's full context pipeline (persona, emotions, diary, SOUL), and injects them into the stream. See :doc:`radio_azuracast`.

Bio Manager Plugin
------------------

The ``bio_manager`` plugin provides persistent storage and retrieval of user biographical information. It automatically injects participant context into LLM prompts, including:

- **User profiles**: Nicknames, short bio, current feelings
- **Chat history**: Recent messages from each participant
- **Last accessed**: Automatic timestamp updates

**Database Schema**:

.. code-block:: sql

    CREATE TABLE bio (
        id VARCHAR(255) PRIMARY KEY,
        known_as TEXT DEFAULT '[]',
        likes TEXT DEFAULT '[]',
        not_likes TEXT DEFAULT '[]',
        information TEXT DEFAULT '',
        past_events TEXT DEFAULT '[]',
        feelings TEXT DEFAULT '[]',
        contacts TEXT DEFAULT '{}',
        social_accounts TEXT DEFAULT '[]',
        privacy VARCHAR(50) DEFAULT 'default',
        created_at TEXT DEFAULT '',
        last_accessed TEXT DEFAULT '',
        last_update TEXT DEFAULT '',
        update_count INT DEFAULT 0
    );

**Learning the profile**: the persona is asked to emit ``bio_update`` when it learns
something, but in practice it almost never does. The Debrief plugin
``plugins/debrief/debrief_situational_notes.py`` therefore asks the model, in the same call
that extracts the situational notes, what the finished turn taught about the person, and
``plugins/debrief/bio_profile.py`` files it: lasting facts into ``information`` (one
sentence per line, oldest rotated out past ``BIO_DEBRIEF_INFORMATION_MAX``, the first line
kept), ``likes``, ``not_likes``, ``known_as``, dated ``past_events`` and the persona's
``feelings`` towards the person. It only profiles the person who wrote the turn (never a
bot or an interface's pseudo-user), shows the model the current profile so it reports only
what is new, and files nothing from an exchange the model judges confidential. Settings:
``BIO_DEBRIEF_ENABLED``, ``BIO_DEBRIEF_MAX_FACTS``, ``BIO_DEBRIEF_INFORMATION_MAX``. Its
writes do not count toward the persona's own one-hour spacing between ``bio_update`` calls.

**Performance Optimizations**:

- **Table Initialization Cache**: Prevents repeated ``_ensure_table()`` calls that caused timeouts
- **Async Operations**: ``get_static_injection()`` is fully async to prevent deadlock with the event loop
- **Connection Pool Tuning**: Reduced pool size to 5 connections to ensure availability

**API Methods**:

- ``get_bio_light(user_id)``: Retrieve lightweight bio for prompt injection
- ``get_bio_full(user_id)``: Retrieve complete user profile
- ``update_bio_fields_auto(user_id, updates)``: Update fields without rate limiting
- ``get_static_injection(message, context_memory)``: Async method for prompt context injection

Emotion Manager Plugin
----------------------

.. versionadded:: 1.0
   Centralized emotional state management with decay, balancing, and persistence.

The ``emotion_manager`` plugin manages SyntH's emotional state with sophisticated psychological modeling. It provides persistent emotional state storage, exponential decay over time, and Plutchik's wheel-based emotion balancing for realistic emotional behavior.

**Key Features:**

- **Persistent Storage**: Emotions stored in database with timestamps
- **Exponential Decay**: Emotions naturally fade over time
- **Emotion Balancing**: Plutchik's wheel opposites reduce conflicting emotions
- **LLM Integration**: Automatic emotion extraction from message tags
- **Global State**: Readable emotional state for WebUI, animations, and plugins

**Architecture:**

The emotion engine consists of three main components:

1. **EmotionState Class**: Represents individual emotions with intensity and decay
2. **EmotionManager Plugin**: core component handling all emotion operations
3. **Database Layer**: Persistent storage with automatic cleanup

**Emotion State Model:**

.. code-block:: python

   @dataclass
   class EmotionState:
       emotion_name: str      # Emotion identifier
       intensity: float       # 0.0-10.0 scale
       timestamp: datetime    # Creation/update time

**Decay Calculation:**

Emotions decay exponentially over time using the formula:

.. math::

   I(t) = I_0 \cdot e^{-\frac{t}{\tau}}

Where:
- :math:`I(t)` = Current intensity
- :math:`I_0` = Initial intensity
- :math:`t` = Time elapsed (seconds)
- :math:`\tau` = Decay half-life (configurable, default 3600s = 1 hour)

**Configuration:**

- ``EMOTION_DECAY_TAU``: Decay half-life in seconds (default: 3600)
- ``EMOTION_DECAY_THRESHOLD``: Minimum intensity before removal (default: 0.1)

**Plutchik's Wheel Balancing:**

The engine implements Plutchik's circumplex model of emotion, where opposite emotions on the wheel naturally suppress each other:

.. code-block:: python

   PLUTCHIK_OPPOSITES = {
       'joy': 'sadness',
       'trust': 'disgust',
       'fear': 'anger',
       'anticipation': 'surprise',
       'happiness': 'sadness',
       'excitement': 'calm',
       # ... extended opposites
   }

**Supported Emotions:**

The engine supports a comprehensive whitelist including Ekman's basic emotions (anger, disgust, fear, happiness, sadness, surprise), Plutchik's complex emotions (joy, trust, anticipation, etc.), and common states (anxiety, calm, confusion, etc.).

**Database Schema:**

.. code-block:: sql

   CREATE TABLE emotion_state (
       id INT AUTO_INCREMENT PRIMARY KEY,
       emotion_name VARCHAR(100) NOT NULL,
       intensity FLOAT NOT NULL DEFAULT 5.0,
       timestamp DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
       updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
       INDEX idx_emotion_name (emotion_name),
       INDEX idx_timestamp (timestamp)
   ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

**API Actions:**

- ``static_inject``: Inject current emotional state into LLM context
- ``get_emotion_state``: Get current emotional state with decay applied
- ``update_emotion_from_tags``: Extract and apply emotions from LLM message tags like ``{emotion intensity}``

**LLM Integration:**

Emotions can be specified in LLM responses using the format ``{emotion intensity}``:

.. code-block:: none

   I'm so excited about this project! {excitement 8.5} {curiosity 7.2}

The engine automatically scans LLM messages for emotion tags and applies them to the emotional state with balancing.

**WebUI Integration:**

The emotional state is exposed to the WebUI for real-time visualization and can trigger animations and visual feedback.

**Troubleshooting:**

- Check ``EMOTION_DECAY_TAU`` configuration for decay issues
- Verify emotion names against ``VALID_EMOTIONS`` whitelist
- Ensure DB credentials are configured correctly
- Check that ``decay_emotions`` is called periodically

* ``emotion_manager`` – Centralized emotional state management with decay and balancing.
* ``blocklist`` – User blocking/unblocking functionality (no configuration).
* ``message_map`` – Message threading and conversation tracking.
* ``message_plugin`` – Send text across registered interfaces (no configuration).
* ``recent_chats`` – Access to recent conversation history.
* ``time_plugin`` – Inject current time and location (no configuration).
* Weather is the ``official/weather`` extension (see :doc:`plugin_platform/index`): the weather of the synth's place in every prompt, and an optional daily update to a chat named in its settings.
* ``tts_lipsync`` – *(Legacy/deprecated)* Generates speech audio from external HTTP TTS servers and broadcasts ``synth:tts-play`` to the WebUI. It is retained only for backward compatibility. New deployments should use the Vox subsystem and register external HTTP TTS providers via the `External Endpoints` UI instead.
  - Additional WebUI-configurable exposed variables:
    - ``TTS_ENABLED`` (boolean): enable/disable the legacy plugin from the WebUI
    - ``TTS_FALLBACK_TO_TEXT`` (boolean): when true, sends a text-only fallback if TTS generation fails
  - Legacy compatibility: the built-in ``http`` Vox engine still supports ``TTS_ENDPOINTS`` and the same payload contract, but this is not the recommended configuration path for new installations.
* ``vox_plugin`` – **Vox** TTS & lip-sync subsystem. Unified pipeline: text cleaning → engine generation → WAV/PCM file write → lip-sync extraction → cross-interface dispatch. Replaces ``tts_lipsync`` as the recommended TTS path. Supports pluggable engines (``http``, ``kitten``); additional TTS models are available through external endpoints (e.g. Harmony). Select the active engine via ``ACTIVE_VOX_ENGINE`` (choose ``disabled`` to turn off). See :doc:`auris_vox`.
* ``auris_plugin`` – **Auris** STT subsystem. Unified transcription entry-point for voice notes and audio files. Supports pluggable engines; the built-in local default is ``vosk`` and external Auris providers can be added through the External Endpoints UI and mapped to ``auris``. Select the active engine via ``ACTIVE_AURIS_ENGINE`` (choose ``disabled`` to turn off). See :doc:`auris_vox`.


Recent Chats Plugin
-------------------

.. versionchanged:: 1.0
   ``update_chat_activity`` is now automatic and no longer exposed to LLM actions.

The ``recent_chats`` plugin manages conversation activity tracking and provides access to recently active chats. Unlike other plugins, this plugin focuses on mechanical operations that don't require LLM reasoning.

**Key Changes in v1.0:**

- **Automatic Activity Tracking**: Chat activity is now tracked automatically when messages are received, eliminating the need for LLM-requested ``update_chat_activity`` actions
- **Centralized Implementation**: Activity tracking is handled in ``core/chat_context_manager.py`` instead of being duplicated across interfaces
- **Reduced Prompt Size**: One less action for the LLM to consider

**Available Actions:**

- ``get_recent_chats``: Retrieve the most recently active chats

**Database Schema:**

.. code-block:: sql

   CREATE TABLE recent_chats (
       chat_id VARCHAR(255) PRIMARY KEY,
       last_active DOUBLE NOT NULL,
       metadata TEXT,
       created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
       INDEX idx_last_active (last_active)
   );

**Automatic Activity Tracking:**

Chat activity is now tracked automatically whenever ``add_message_to_context()`` is called:

.. code-block:: python

   # Automatic - no LLM intervention required
   asyncio.create_task(update_chat_activity(
       chat_id=extracted_chat_id,
       metadata={
           'username': sender_name,
           'user_id': sender_id,
           'interface_path': interface_path
       }
   ))

**Benefits:**

- **Performance**: Eliminates unnecessary LLM decision-making for basic tracking
- **Consistency**: All interfaces track activity the same way
- **Maintenance**: Single implementation point for activity tracking logic

**Development Plugins** (in ``plugins_dev/`` directory):

* ``event`` – Schedule and deliver reminders. Requires ``DB_HOST``, ``DB_PORT``, ``DB_USER``, ``DB_PASS``, ``DB_NAME`` and optional ``CORRECTOR_RETRIES``.
* ``reddit_plugin`` – Submit posts and comments to Reddit. Requires ``REDDIT_CLIENT_ID``, ``REDDIT_CLIENT_SECRET``, ``REDDIT_USERNAME``, ``REDDIT_PASSWORD`` and ``REDDIT_USER_AGENT``.
* ``terminal`` – Run shell commands or interactive sessions. Uses ``TELEGRAM_TRAINER_ID`` to authorize access.

Terminal Plugin
---------------

The ``terminal`` plugin provides secure access to shell execution:

- **Single Commands**: Execute one-off shell commands with output capture
- **Persistent Sessions**: Maintain interactive shell sessions for complex workflows
- **Security**: Limited to authorized trainer IDs only
- **Output Handling**: Captures both stdout and stderr with proper encoding

Event Plugin
------------

The ``event`` plugin manages scheduled reminders:

- **Database Storage**: Events stored in MariaDB with timezone support
- **Background Processing**: Asynchronous scheduler checks for due events
- **Flexible Scheduling**: Support for various time formats and recurrence
- **Cross-Platform Delivery**: Events delivered through any active interface

AI Diary Personal Memory
-------------------------

The ``ai_diary`` plugin implements a sophisticated personal memory system:

* Record what synth says to users in conversations
* Store personal thoughts about each interaction
* Track emotions experienced during conversations
* Build relationships and remember users over time

This creates a more human-like memory system compared to traditional technical logging.
The plugin automatically injects recent diary entries into prompts, giving synth
context about past conversations.

.. note::
   For complete usage instructions and API reference, see :doc:`ai_diary_personal_memory`.

The plugin requires database access and automatically creates the necessary tables
on first run. In development, use ``recreate_diary_table.py`` to reset the table
structure.

Plugin Registration System
--------------------------

Plugins are automatically discovered and loaded through the core initializer:

1. **File Discovery**: Core scans ``plugins/`` directory recursively for ``*.py`` files
2. **Import & Inspection**: Each file is imported and checked for ``PLUGIN_CLASS``
3. **Instantiation**: Compatible classes are instantiated (must have parameterless constructors)
4. **Registration**: Plugins register themselves with ``register_plugin()``
5. **Capability Reporting**: Plugins provide action schemas and metadata

This design ensures that plugins are completely decoupled from the core - adding a new plugin requires only placing the file in the correct directory.

Developing Plugins
------------------

Creating a new plugin is straightforward. All plugins should extend ``AIPluginBase`` and follow these patterns:

Plugin Layout, Metadata and WebUI Presentation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. versionadded:: 1.1
   Declarative ``get_metadata()`` contract, per-plugin ``icon.png`` /
   ``guide.md`` assets, macro-categories, and centralized runtime
   enable/disable.

A plugin may live either as a single ``plugins/my_plugin.py`` file or, when it
ships assets, as a self-contained package folder::

   plugins/my_plugin/
       __init__.py
       my_plugin.py        # the plugin module (exports PLUGIN_CLASS)
       icon.<ext>          # optional icon (png/svg/webp/jpg/jpeg/gif) for the WebUI banner
       guide.md            # optional Markdown guide (single source of truth)

The folder layout is preferred for anything that ships an icon or a guide,
because both assets are resolved relative to the plugin's on-disk directory.

**The get_metadata() contract**

Every plugin may override ``get_metadata()`` to declare how it appears in the
classic WebUI *Plugins* tab and how it is documented. All keys are optional;
the loader derives sensible defaults reflectively when a key is omitted.

.. code-block:: python

   def get_metadata(self) -> dict:
       return {
           "name": "my_plugin",
           "display_name": "My Plugin",
           "description": "One-line summary shown in the detail pane.",
           "category": "Various",   # WebUI grouping (see below)
           "icon": "icon.<ext>",    # relative to the plugin directory
           "guide": "guide.md",     # relative to the plugin directory
           # Optional "Run Now" button in the detail pane:
           "runnable": True,
           "run_action": "run_now",     # action POSTed to /api/components/run
           "run_label": "Run Now",      # button caption
           "run_title": "Trigger a one-shot run",  # tooltip
           # Runtime toggling:
           "disable_allowed": True,     # False keeps the plugin always-on
       }

**Macro-categories**

Plugins are grouped in the WebUI under one of these macro-categories:
``Core``, ``Interfaces``, ``Grillo``, ``Vessels``, ``Agent``, ``Recon``,
``Various``. An explicit ``category`` in ``get_metadata()`` always wins. When
omitted the loader auto-derives it from the plugin location (e.g. anything under
``interface/`` → *Interfaces*, under ``grillo/`` → *Grillo*) or from the
structural ``recon_*`` module-name convention (→ *Recon*), falling back to
*Various*. Derivation is deterministic and language-independent — it never
matches on message content.

**Icons**

Place an ``icon.<ext>`` (recommended 256×256) alongside the plugin. The
plugin/interface manager — not the plugin itself — discovers the icon by
scanning the plugin's on-disk directory for an ``icon.<ext>`` file, accepting
any of ``png``, ``svg``, ``webp``, ``jpg``, ``jpeg``, ``gif`` (resolved in that
priority order) and deriving the MIME type automatically. The WebUI serves it
from ``/api/plugins/<name>/icon`` (path-confined to the plugin directory).
Plugins without an icon automatically fall back to the SyntH logo.

A third-party brand/trademark logo may be committed **only** if the owner's
licence, trademark policy, or press kit **explicitly permits** using the mark to
refer to that software/service. When permitted, use it **unmodified**, solely to
refer to the original project (never as SyntH's own branding), and record the
grant in ``LICENSE_EXTERNAL.md`` at the repo root. If the licence does not grant
this, ship an original non-branded glyph or rely on the SyntH logo fallback.

**Guides (single source of truth)**

Ship a ``guide.md`` alongside the plugin. It is the *single source of truth*
for that plugin's documentation and is consumed in two places:

- the WebUI renders it at runtime in the plugin detail pane;
- the Sphinx build collects every ``plugins/*/guide.md`` **and** every
  ``plugins/*.guide.md`` into ``docs/plugins/generated/`` (via the
  ``_collect_plugin_guides`` hook in ``docs/conf.py``) and lists them under
  :doc:`plugins/generated_index`.

Folder plugins keep the guide as ``plugins/<name>/guide.md``. **Single-file
plugins** (a bare ``plugins/<name>.py`` with no folder) ship the guide as a
sibling file ``plugins/<name>.guide.md`` — the WebUI's ``_read_plugin_guide``
falls back to that path and the Sphinx collector globs it too.

Write the guide once next to the plugin — never duplicate it as a separate
``.rst`` under ``docs/``.

**Centralized runtime enable/disable**

Plugins can be toggled at runtime from the WebUI (``POST
/api/components/toggle``) without a restart. Disabling performs a true unload
and leaves a *ghost* record so the plugin still appears greyed-out in the list;
re-enabling reloads and re-registers its actions. Set
``disable_allowed: False`` for message-chain-critical plugins that must never
be turned off. The status LED reflects state: green = loaded and active,
red = loaded but broken, grey = disabled.

Action Plugin
~~~~~~~~~~~~~

Action plugins provide executable actions that can be called via JSON. Actions are defined using a structured schema format that optimizes prompt size while maintaining full functionality.

.. code-block:: python

   from core.ai_plugin_base import AIPluginBase
   from core.core_initializer import core_initializer, register_plugin

   class MyActionPlugin(AIPluginBase):
       def __init__(self):
           # Register with the core system
           register_plugin("myplugin", self)
           core_initializer.register_plugin("myplugin")

       @staticmethod
       def get_supported_action_types() -> list[str]:
           """Return action types this plugin handles."""
           return ["my_action"]

       def get_supported_actions(self) -> dict:
           """Return schema for all supported actions using the new optimized format."""
           return {
               "my_action": {
                   "schema": {
                       "type": "object",
                       "properties": {
                           "value": {
                               "type": "string",
                               "description": "The value to process"
                           },
                           "option": {
                               "type": "boolean",
                               "description": "Optional flag"
                           }
                       },
                       "required": ["value"]
                   },
                   "brief": "Execute my custom action with a value",
                   "examples": {
                       "description": "Execute my custom action with a value. The option flag controls additional behavior.",
                       "instructions": {
                           "when_to_use": "Use this action when you need to process a value with optional configuration",
                           "common_pitfalls": ["Ensure value is not empty", "Boolean option defaults to false"]
                       },
                       "examples": [
                           {
                               "scenario": "Basic value processing",
                               "payload": {"value": "hello world"}
                           },
                           {
                               "scenario": "Processing with option enabled",
                               "payload": {"value": "hello world", "option": true}
                           }
                       ]
                   }
               }
           }

       def validate_payload(self, action_type: str, payload: dict) -> list[str]:
           """Validate action payload before execution."""
           errors = []
           if action_type == "my_action" and "value" not in payload:
               errors.append("payload.value is required")
           return errors

       async def handle_custom_action(self, action_type: str, payload: dict):
           """Execute the action logic."""
           if action_type == "my_action":
               # Perform your action here
               result = process_value(payload["value"])
               return result

   # Required: Export the plugin class
   PLUGIN_CLASS = MyActionPlugin

Action Schema Format
~~~~~~~~~~~~~~~~~~~~

.. versionadded:: 1.0
   New optimized action schema format for reduced prompt sizes.

Actions are defined using a structured three-tier format that optimizes LLM prompt size while maintaining full functionality:

**Schema Tier** (JSON Schema)
    Defines the structure, field types, and required fields. Used for validation and LLM prompt generation.

**Brief Tier** (One-line description)
    Concise description of what the action does. Included in LLM prompts for context.

**Examples Tier** (Detailed documentation)
    Comprehensive descriptions, usage instructions, and examples. Used only by the corrector when LLM makes mistakes.

.. code-block:: python

   {
       "my_action": {
           "schema": {
               "type": "object",
               "properties": {
                   "field_name": {
                       "type": "string",  # or "number", "boolean", "array", "object"
                       "description": "What this field does",
                       "enum": ["option1", "option2"]  # optional: restrict to specific values
                   }
               },
               "required": ["field_name"]  # array of required field names
           },
           "brief": "One-line description of what the action does",
           "examples": {
               "description": "Detailed description with usage context and edge cases",
               "instructions": {
                   "when_to_use": "When to use this action",
                   "common_pitfalls": ["Common mistakes to avoid"],
                   "notes": ["Additional important information"]
               },
               "examples": [
                   {
                       "scenario": "Description of use case",
                       "payload": {"field_name": "example_value"}
                   }
               ]
           }
       }
   }

**Field Types Supported:**

- ``"string"`` - Text values
- ``"number"`` - Numeric values (integers/floats)
- ``"boolean"`` - True/false values
- ``"array"`` - Lists of values
- ``"object"`` - Nested objects

**Schema Validation:**

The schema follows JSON Schema standards and is automatically validated. Use ``enum`` to restrict values to specific options:

.. code-block:: python

   "priority": {
       "type": "string",
       "enum": ["low", "medium", "high"],
       "description": "Message priority level"
   }

**Backward Compatibility:**

The old format (``description``, ``required_fields``, ``optional_fields``) is automatically converted to the new format. Existing plugins continue to work without changes.

Plugin Flow
-----------

The plugin system integrates seamlessly with the message chain:

.. graphviz::

    digraph plugin_flow {
         rankdir=LR;
         node [shape=box, style=rounded];
         A [label="1. Plugin auto-discovered\nand instantiated"];
         B [label="2. Plugin registers actions\n→ available_actions"];
         C [label="3. Plugin provides instructions\n→ action_instructions"];
         D [label="4. LLM generates JSON\naction request"];
         E [label="5. Action parser routes\nto plugin"];
         F [label="6. Plugin executes logic\nand returns result"];

         A -> B -> C -> D -> E -> F;
    }

**Step-by-step integration:**

1. **Auto-Discovery**: Core initializer finds and loads plugin from filesystem
2. **Registration**: Plugin registers its supported actions with the system
3. **Instruction Provision**: Plugin provides usage instructions for LLM integration
4. **Action Generation**: LLM creates JSON actions based on available capabilities
5. **Routing**: Action parser matches actions to appropriate plugin handlers
6. **Execution**: Plugin performs the requested operation and returns results

Best Practices
--------------

**Action Schema Design**
    Use the new three-tier action format for optimal prompt efficiency. Keep ``brief`` descriptions under 100 characters.

**Schema Validation**
    Define comprehensive JSON schemas with proper types and constraints. Use ``enum`` for restricted values.

**Brief Descriptions**
    Write concise, actionable descriptions for the ``brief`` field. Focus on what the action does, not how.

**Examples Documentation**
    Provide comprehensive examples in the ``examples`` tier. Include common use cases, edge cases, and error scenarios.

**Security First**
    Always validate inputs and restrict access to authorized users only.

**Error Handling**
    Provide meaningful error messages and handle edge cases gracefully.

**Documentation**
    Include clear descriptions and examples in the ``examples`` tier for corrector assistance.

**Testing**
    Test plugins independently before integration with the full system.

**Performance**
    Consider async operations for I/O-bound tasks to maintain responsiveness.

For examples, examine existing plugins like ``plugins/ai_diary.py`` (new format) or ``plugins/terminal.py`` (legacy format) in the repository.
