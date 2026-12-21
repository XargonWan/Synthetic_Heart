Extracting the remaining plugins: what each one needs
=====================================================

Status as of 2026-12-01 (updated after the first ports). The plugins left in ``plugins/`` that are to become extensions (decisions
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
``media`` (files in and out), ``core.info`` (also the synth's place and time zone),
``chats.deliver`` (send a message or ask for a turn in a chat the operator wrote in a ``chat = true``
setting), ``extensions.list``.

.. list-table::
   :header-rows: 1
   :widths: 16 8 22 54

   * - Plugin
     - Lines
     - Core modules it uses
     - Ready, and what is missing
   * - ``home_assistant`` (*no auto*, Scarlet-Raine)
     - 2,605
     - config, outbound files, time zone, beats, plugin base
     - **Ported** (``extensions/home_assistant`` in the Scarlet-Raine repository, tested against a
       fake Home Assistant). It needed four things the platform did not have, now built: blocks
       that ride only some turns or replace the built-in weather and location
       (``actions.inject``: ``when``, ``beat_types``, ``supersedes``), ``timezone.set``, an
       action that returns files and data, and the turn's beat flag in ``action.execute``. Not
       carried: ``hass_image_edit`` and the notification picture (they read a file from the
       Core: see *file inputs* below). The in-tree plugin is still there until a real run.
   * - ``agpeer`` (*no auto*, Scarlet-Raine)
     - 932
     - config, plugin base, registry
     - **Ported** (``extensions/agpeer`` in the same repository, tested against a fake agpeer
       core, with its download sandbox and the destructive-verb gate checked). The in-tree plugin
       is still there until a real run.
   * - ``pdf_voice`` (*no auto*, Scarlet-Raine)
     - 669
     - ``vox_plugin``, outbound files, interface paths, config
     - **Not worth extracting: redundant, retired** (commit ``f2cee45d``). ``document_skill`` gives
       the chapters of a PDF or DOCX and the model sends each one as a message with
       ``send_as_voice`` (the Core makes the speech and delivers it as a voice message), to any
       chat and with the file sandbox applied. What the plugin did beyond that moved into
       ``document_skill``: chapters from the PDF's bookmarks, long chapters cut into parts
       (``max_section_chars``) and ``document_read_on_avatar`` / ``document_stop_reading``.
   * - HTTP voice engine (``plugins/vox_engines/http.py``)
     - 393
     - ``vox_registry``, ``vox_base``
     - **Not worth extracting: redundant.** Its two payload styles are already covered: the
       legacy ``{text, voice_wav}`` one by the *custom* endpoint's ``LegacyHttpTTSAdapter``
       (``core/external_endpoints/adapters/custom_tts_adapter.py``) and the Fish Audio one by
       ``official/protocol_fish``. Retire it, with a migration of ``HTTP_TTS_*`` into an
       endpoint (the pattern of ``core/migrations_llm_engines.py``).
   * - ``weather_plugin`` (*no auto*)
     - 1,034
     - db, calendar events, ``auto_response``, time zone, the Core's location setting
     - **Ported** and removed (``official/weather``, commit ``62c149b6``). It needed the synth's
       place and time zone (``core.info``) and a proactive turn to a chat on another interface
       (``chats.deliver``: the operator writes the chat in a setting, the extension can reach
       only that one). The daily schedule is its own clock plus the date it last sent in
       ``storage``, so no recurring-event API was needed. Not carried: ``/api/weather/current``.
       Open: with Home Assistant also supplying the weather, the model sees both blocks (the
       ``supersedes`` of Home Assistant only replaces a built-in provider).
   * - ``web_search`` + ``web_search_plugin`` (*auto*)
     - 1,839
     - db (``web_search_tasks``), ``cortex_registry`` and ``auto_response`` (the cortex as a text
       processor), interface paths, URL safety, Recon
     - Decided: the **Core**, and no API is built for it. Extracting it would have meant a public
       call that runs the cortex as a bare text processor (no persona, no tools, no safety
       layer) for the summary: any extension could then use the model outside the message
       chain, which is the bypass the platform exists to prevent. So the plugins stay in
       ``plugins/`` as core components (the operator can still switch them off; the Core does not
       need them to run). ``web_search_plugin`` is the action the model uses, ``web_search`` is
       the engine and the background orchestrator that Recon triggers and the Vessel's
       knowledge client reads; SearXNG is a compose service.
   * - ``document_skill`` (*auto*)
     - 374
     - ``agent_fs_roots``, plugin base
     - **Ported** (``official/document_skill``, installed by default; a synth past its first
       start fetches it through the legacy migration unless the plugin was off). It needed no
       new API: the *file inputs* give it a copy of the file the model names, checked by the
       Core's outbound sandbox, so the operator-chosen file area is not needed. The in-tree
       plugin is removed (:doc:`removed_code`).
   * - ``blocklist``
     - 351
     - db
     - Decided: the **Core**. The Core asks it about every sender before a message is queued
       (``message_queue``), announces ``/block``, ``/unblock`` and the list itself
       (``register_blocklist_commands``) and migrates its table; it is a core component that cannot be
       switched off (``CORE_PLUGIN_SHORT_NAMES``).
   * - ``bio_manager`` (*auto*)
     - 1,814
     - db, user utils, bot ward
     - Decided: the **Core**, after reading what ties it in. The Core knows its
       actions by name (``bio_update``, ``bio_full_request`` in ``action_parser``), the prompt
       engine has a ``participants`` section it renders itself (the sender of the turn marked,
       bots, short bios, feelings; ``prompt_engine.py``), ``ai_diary`` and the action parser read
       the same participant list, and ``core/db.py`` creates its table. An extension would need
       the Core to hand it the turn's participants and the sender's identity and then still
       render them: the profile of the people the synth talks to is a Core concept, not an add-on.
       It stays in ``plugins/`` as a core component the operator can switch off (the prompt simply
       has no participant bios).
   * - ``ai_diary`` (*auto*)
     - 2,405
     - db, config, cortex registry, history, **GRILLO** (``grillo_plugin``)
     - Decided: the **Core**. It is tied to GRILLO, which is Core (it calls Grillo's
       implementation and the cortex), and an extension would need the call that runs the cortex
       as a bare text processor, which the platform does not offer (:doc:`security_analysis`).
       It stays in ``plugins/`` as a core component the operator can switch off.
   * - ``emotion_manager`` (*auto*)
     - 1,214
     - db, plugin base, Karada (``animation_handler``)
     - Decided: the **Core**. The Core reads it in seven places (emotion state in prompts and
       the soul) and it drives the avatar's face through Karada; an "emotion provider" for an
       extension would only have moved the same code behind a call. It stays in ``plugins/`` as
       a core component the operator can switch off, and the synth runs without it (no emotion state
       in the prompt, no emotion-driven face).
   * - ``tts_lipsync``
     - 606
     - Karada, voice delivery, interface traits
     - Decided: part of Karada (Core), not an extension.
   * - ``mate_engine`` (*no auto*, experimental)
     - 141
     - ``core.webui`` (the outbox), animation uploads
     - **Not worth extracting: redundant, retired** (commit ``53107a87``). ``send_mate_message``
       is the WebUI's own ``message_integration`` action (``source`` ``mate``), and promoting an
       upload is the operator's ``POST /api/animations/promote`` (still guarded by
       ``SYNTH_MATEENGINE_PROMOTE_ENABLED``). The model can no longer promote an upload by itself.
   * - ``recent_chats``, ``message_map``, ``time_plugin``
     - 252, 401, 61
     - db, ``chat_history_cache``
     - Decided: the Core. They read the chat history the Core owns.

Order that costs least
----------------------

#. Done: ``home_assistant`` and ``agpeer``; *file inputs* are built (``document_skill`` and Home
   Assistant's two missing pieces can use them); the HTTP voice engine and ``pdf_voice`` are
   retired, not ported.
#. Decided Core: ``web_search`` and ``web_search_plugin`` (no public call to run the cortex).
#. Done: ``weather_plugin`` (needed ``core.info`` and ``chats.deliver``).
#. Decided Core: ``blocklist`` and ``bio_manager``.
#. Decided Core: ``ai_diary`` and ``emotion_manager`` (both switchable by the operator).
