Remaining Work and Designs
==========================

What the platform has **not** moved out of the Core yet, why, and the API each piece
needs first. Status as of 2026-12-09.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Piece
     - Why it is not done
     - What it needs first
   * - Discord
     - **Done in the Core**: the in-tree interface and the Core's Discord names are gone;
       ``official/discord`` (plugins repository, not a default) replaces it, and the settings
       migration carries it over. Nothing has been run against a real Discord server.
     - A run against a test bot and server by hand (text, thread, DM, files, voice
       join/leave, a spoken call, ``/leave``), then Gemini Live voice in a channel (the
       extension announces ``stream=True`` and plays ``call.stream`` / drops it on
       ``call.flush``; tested against fakes only).
   * - Live engines
     - **The API and the engine exist** (``live.*``, ``mode: "live"`` calls,
       ``synth_sdk.live``; see :doc:`extension_runtime`; ``official/gemini_live`` in the
       plugins repository, not a default): the model connection, tool declarations,
       reconnection with session resumption and go-away, manual speech detection. The Core's
       ``LiveCallBridge`` holds the call, and ``memory_search`` and ``chat_history_cache``
       already talk to it. **Nothing has been run against the real Gemini Live API**: the
       engine is tested against a fake connection only. The in-tree manager is gone
       (:doc:`removed_code`), so a Live call exists **only** through the extension.
     - A run by hand against Gemini with a test key (a call that hears, answers, calls a
       tool, is interrupted, survives the ten-minute reconnect). The settings migration is done
       (``core/extensions/legacy.py``): the extension is fetched, with ``GEMINI_API_KEY`` and the
       ``LIVE_*`` options, only when a Live engine was **chosen** (``LIVE_CORTEX``), because the
       key alone also serves the LLM engines. Not carried over from the old manager: syncing the
       chat into the model while a call runs (only new messages are forwarded), deferring
       context while the *interface* is still playing (only while the model is still
       generating), the avatar's mouth.
   * - Rift Vessel adapters (M8b)
     - **RetroXR is an extension** (``official/retroxr``): connector API, the Vessel API
       (``vessel.enter/leave/describe_body/busy/forget_chat``), Goals API, voice, Karada
       transport and an extension WebSocket route carry it; the mod connects to
       ``/x/official/retroxr/ws/rift``. The exploration module moved to ``synth_sdk``. What
       stays Core is what is not RetroXR's: the idle beat, the session and the goals.
     - **Minecraft is an extension** too (``official/minecraft``): the Vessel keeps its goals,
       bases, quests and the consulting of the wiki; Node.js and the bridge's packages are
       fetched by the Core at install (``[[requires.runtimes]]``). VRChat and Skyrim do not
       exist yet. RetroXR against the real mod and Minecraft against a real server
       (:doc:`manual_checklist`).
   * - VRM renderer, format-agnostic Karada (M8c)
     - **Done in the code (2026-12-08):** the payloads are ``avatar_*``, the chat page has a stage
       slot and the VRM view is ``official/vrm_renderer`` (:doc:`karada_renderer_design`).
     - A run in a browser against the real chat page (the avatar loads, speaks, reacts to touch,
       the pop-out and the call camera work), with the renderer present, absent and booting.
   * - Skins and the renderer they need
     - **Done (2026-12-09):** a skin declares the renderers it works on
       (``[[provides.skins]] renderers = ["vrm"]``, a format token the Core does not know in
       advance); installing a skin installs a renderer for that format when none is there, and
       the Store shows "Works with vrm".
     - Hand test with a second renderer format once one exists (:doc:`manual_checklist`).
   * - The avatar and the commands
     - **Done (2026-12-09):** with no uploaded avatar it is the SyntH logo (the heart with the
       blue eye) on every interface and in the Settings preview (:doc:`../synth_avatar`).
       Extensions add slash commands with ``commands.register`` and the Core's own components
       announce theirs the same way (``/diary``, ``/block``, ``/purge_map``, ``/task``, ``/vox``,
       ``/auris``, ``/iris``, ``/live``); see "Commands" in :doc:`extension_runtime`.
     - The manual checks in :doc:`manual_checklist` ("Component commands", the avatar items).
   * - ``engines/external_engines/*``
     - **Removed** (:doc:`removed_code`): the endpoint system serves the same providers.
     - One real turn per provider through the endpoint of the same name, which the start-up
       migration creates from the old keys (:doc:`legacy_engines_audit`).
   * - OpenAI, Gemini, Anthropic, ``custom`` protocols
     - Deliberately kept in the Core: the prompt and tool renderers and the cortex bridge
       are built around them.
     - A decision from the maintainers, not work.

Decisions that block Karada
---------------------------

The Karada piece is large and needs choices only the maintainers can make; the facts are in
:doc:`karada_renderer_design`.

**Minecraft as an extension: done (2026-12-07).** ``official/minecraft`` (``extensions/minecraft`` of
the official plugins repository) is the old 6,000-line connector on the Vessel's API: its bases and
quests are the Vessel's (``bases.*``, ``quests.*``, same scope as before, so what is stored is found
as it is), its goals the Goals API's (``goals.*``, with ``set_plan`` and ``set_step``), the visit's
log ``vessel.activity``, the cancelling of obsolete beats ``vessel.supersede_beats``, the Vessel's
tunables ``vessel.settings``, the consulting of minecraft.wiki the Vessel's (the connector only
says what its world is: :doc:`vessel_knowledge_design`, still evolving), and its 11 settings are
the extension's own (``[config.KEY]`` in its manifest, ``ctx.config``). Node.js and the bridge's
packages come from ``[[requires.runtimes]]`` (:doc:`extension_runtime`, "Frameworks"). The settings
of the old component are carried over by the legacy migration (the extension is fetched when a
history under ``vessel/minecraft`` exists or the server address was changed). ``plugins/rift_vessel/minecraft/``,
``interface/minecraft_provisioner.py``, ``interface/node_runtime.py`` and the ``/minecraft provision``
command left the Core; ``git log --diff-filter=D -- plugins/rift_vessel/minecraft/minecraft.py`` finds
them. **Not tried against a real Minecraft server** (only fake bridges): see the manual checklist.

Order
-----

#. Duplex streaming API, then Live, then Discord (text, actions, calls, Live).
#. Vessel adapters, one at a time (retroxr, minecraft: done; vrchat, skyrim), on the connector API
   (``provides.vessels``) with the Vessel, Goals and Karada APIs.
#. Karada logical state, then the VRM renderer.
#. Retire the legacy LLM engines and the old ``plugins/``/``interface/`` scans.
