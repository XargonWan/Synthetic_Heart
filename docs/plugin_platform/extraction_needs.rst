Extracting the remaining plugins: what each one needs
=====================================================

Status as of 2026-12-01. The plugins left in ``plugins/`` that are to become extensions (decisions
in the TODO file: *auto* is installed at the first start, *no auto* is only in the catalog), and
what each of them takes from the Core today, read from its imports (``core.*``, other plugins).
This is a map from the imports, **not** a reading of every function: a row says where the
trouble is likely to be, and the first real port will correct it.

APIs that exist (the extension side is ``synth_sdk``): ``config``, ``storage`` (key/value, per
extension), ``stats`` (write, and read with ``stats.read``), ``events``, ``log``,
``interfaces.*`` (an interface, with actions), ``actions.provide`` and ``actions.inject`` (actions
for the model and blocks of text in every prompt), ``recon.contribute``, ``turns`` (ask the Core
for a turn), ``voice`` (speak, transcribe), ``karada.*`` (frames, presence), ``vessel.*``,
``live.*``, ``calls.*``, ``endpoints``, ``web.*`` (static, routes, sockets), ``ui`` slots,
``media`` (files in and out), ``core.info``, ``extensions.list``.

.. list-table::
   :header-rows: 1
   :widths: 16 8 22 54

   * - Plugin
     - Lines
     - Core modules it uses
     - Ready, and what is missing
   * - ``home_assistant`` (*no auto*, Scarlet-Raine)
     - 2,605
     - config, outbound files, time zone, plugin base
     - **Ready**: actions, injected house state, config, its own polling. Check: how it hands a
       file (a camera picture) to a chat (``media``).
   * - ``agpeer`` (*no auto*, Scarlet-Raine)
     - 932
     - config, plugin base, registry
     - **Ready** by its imports (actions and config); read what it talks to.
   * - ``pdf_voice`` (*no auto*)
     - 669
     - ``vox_plugin``, outbound files, interface paths, config
     - **Nearly ready**: ``voice`` (speak) and ``media`` exist; it calls ``plugins.vox_plugin``
       directly, which becomes a ``voice`` call.
   * - HTTP voice engine (``plugins/vox_engines/http.py``, *no auto*, if kept)
     - 393
     - ``vox_registry``, ``vox_base``
     - **Ready**: the same shape as ``vox_kitten`` (a Vox engine extension).
   * - ``weather_plugin`` (*no auto*)
     - 1,034
     - db, calendar events, ``auto_response``, time zone, the Core's location setting
     - **Missing**: (1) an API to schedule a recurring daily event that comes back to the
       extension (it uses the Core's ``scheduled_events`` table); (2) the synth's location and
       time zone from ``core.info``; (3) a proactive turn to a chosen interface (``turns`` may
       cover it).
   * - ``web_search`` + ``web_search_plugin`` (*auto*; to be **one** extension)
     - 1,839
     - db (``web_search_tasks``), ``cortex_registry`` and ``auto_response`` (the cortex as a text
       processor), interface paths, URL safety, Recon
     - **Missing**: a call that runs the cortex as an aseptic text processor (no persona, no
       tools) for the summary. ``web_search_plugin`` is the action the model uses, ``web_search``
       is the engine and the background orchestrator that Recon triggers
       (``recon_web_search.py``) and the Vessel's knowledge client reads: one extension, with
       the Recon contribution (``recon.contribute``) and the delivery turn (``turns``). The task
       table goes to ``storage``. Rift Vessel's ``knowledge_client`` imports the engine
       directly: it needs a call to the extension.
   * - ``document_skill`` (*auto*)
     - 374
     - ``agent_fs_roots``, plugin base
     - **Missing**: files under the folders the operator allows for the agent. No API gives an
       extension a sandboxed file area chosen by the operator.
   * - ``blocklist`` (*no auto*, experimental)
     - 351
     - db
     - **Missing**: a hook that lets an extension refuse a message before it is queued (the
       Core would have to ask it, with a time limit). Its table goes to ``storage``.
   * - ``bio_manager`` (*auto*)
     - 1,814
     - db, user utils, bot ward
     - **Missing**: the Core's user profile and identity (who is this sender); the *Activity*
       tab it must register is the ``activity`` UI slot, which exists. Its tables go to
       ``storage``.
   * - ``ai_diary`` (*auto*)
     - 2,405
     - db, config, cortex registry, history, **GRILLO** (``grillo_plugin``)
     - **Missing, hard**: it is tied to GRILLO, which is Core (it calls Grillo's implementation
       and the cortex). Needs the cortex-as-text-processor call, the chat history and a way for
       GRILLO to ask it for an entry. The *Activity* tab is the ``activity`` slot.
   * - ``emotion_manager`` (*auto*; an extension for legal, not technical, reasons)
     - 1,214
     - db, plugin base, Karada (``animation_handler``)
     - **Missing, hard**: the Core reads it in seven places (emotion state in prompts and the
       soul). Those reads have to go through ``actions.inject`` and a Core-side "emotion
       provider" that is absent when the extension is, so that a synth without it still runs.
   * - ``tts_lipsync``
     - 606
     - Karada, voice delivery, interface traits
     - Decided: part of Karada (Core), not an extension.
   * - ``mate_engine`` (*no auto*, experimental)
     - 141
     - ``core.webui`` (the outbox), animation uploads
     - **Missing**: web routes of the Core it calls into; it needs the ``web.routes`` of its own
       and a way to hand it the animation uploads.
   * - ``recent_chats``, ``message_map``, ``time_plugin``
     - 252, 401, 61
     - db, ``chat_history_cache``
     - Decided: the Core. They read the chat history the Core owns.

Order that costs least
----------------------

#. ``home_assistant`` and ``agpeer`` (Scarlet-Raine's repository), the HTTP voice engine and
   ``pdf_voice``: no new Core API.
#. ``web_search`` (one extension) after the cortex-as-text-processor call.
#. ``weather_plugin`` after a recurring-event API and the location in ``core.info``.
#. ``document_skill`` after an operator-chosen file area; ``blocklist`` after a pre-queue hook;
   ``bio_manager`` after the user-profile API.
#. ``ai_diary`` and ``emotion_manager`` last: they need the Core to be able to run without them.
