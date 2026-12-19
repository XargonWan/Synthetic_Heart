Removed code
============

Code that left the Core because an extension or the endpoint system replaced it. Each
deletion is a commit of its own (hash below); to read a file again:
``git log --diff-filter=D -- <path>`` finds the commit that removed it, and
``git show <hash>^:<path>`` prints it. All of it is also in the ``develop`` branch of the
repository as it was deployed.

.. list-table::
   :header-rows: 1
   :widths: 14 38 48

   * - Commit
     - Removed
     - Replaced by
   * - ``9f1166e4``
     - ``plugins/home_assistant``, ``plugins/agpeer`` and ``tests/test_agpeer_plugin.py``
     - ``scarlet-raine/home_assistant`` and ``scarlet-raine/agpeer`` in the Raine plugins
       repository. Not carried: ``hass_image_edit`` and the notification picture (they need a
       file input that reads a file from the Core).
   * - ``f49f9102``
     - ``plugins/vox_engines/http.py`` (the HTTP voice engine, ``HTTP_TTS_*``)
     - The *custom* endpoint (``LegacyHttpTTSAdapter``) for the ``{text, voice_wav}`` payload
       and ``official/protocol_fish`` for Fish Audio. No migration: the rows
       ``HTTP_TTS_*`` stay in ``config`` unused.
   * - ``7e3c44c4``
     - ``plugins_dev/`` (``gasmask``, ``reddit_plugin``, ``terminal``, an example) and
       ``interface_dev/`` (``reddit_interface``, ``x_interface``, an example, a minimal
       Minecraft bridge) and ``plugins/terminal_deprecated.py``
     - Nothing: they were experiments and none was ported. To work on one, make it an extension
       (the template branch of the official plugins repository) starting from the old file.
   * - ``2955a5f6``
     - ``core/live_session_manager.py``, ``plugins/live_engines/gemini.py``, ``engines/live/``
     - ``official/gemini_live`` in the Raine repository and the Core's ``LiveCallBridge``. Not
       carried: syncing the chat into the model while a call runs, deferring context while the
       interface is still playing, the avatar's mouth.
   * - ``86d6abd8``
     - ``engines/`` (``external_engines``: ``anthropic``, ``gemini_api``, ``openapi``,
       ``openrouter``, ``xai_grok`` and ``dev/``; ``agent``) and their four test files
     - External endpoints (:doc:`../llm_engines`). Keys and options migrate at start-up
       (``core/migrations_llm_engines.py``).
   * - ``71584d37``
     - ``register_default_engines`` (engine auto-discovery) and the dev-components switch
       (``enable_dev_components``, ``docs/dev_components.rst``)
     - Nothing: there is nothing left to discover.
   * - ``3dfe151f``
     - ``plugins/document_skill`` and its tests
     - ``official/document_skill`` in the official plugins repository.
   * - ``62c149b6``
     - ``plugins/weather_plugin`` and its tests (and, after it, the Core's reads of it:
       ``/api/weather/current``, the ``action_parser`` special case, the event plugin's
       self-managed owners, ``delete_scheduled_events_by_created_by``,
       ``get_due_events_by_created_by``)
     - ``official/weather`` in the official plugins repository. Its scheduled daily event is
       deleted at start-up (``migrate_weather_events``); the settings move through
       ``core/extensions/legacy.py``. Not carried: ``/api/weather/current`` (nothing in the WebUI
       read it).
   * - ``f2cee45d``
     - ``plugins/pdf_voice`` (``pdf_to_voice``, ``PDFVOICE_*``) and its tests
     - ``official/document_skill`` plus ``send_as_voice`` (its guide says how to read a
       document aloud; bookmarks, parts and the avatar reading are in it too). The
       ``PDFVOICE_*`` rows stay in ``config`` unused.
   * - ``53107a87``
     - ``plugins/mate_engine`` (``send_mate_message``, ``promote_upload``) and its tests
     - Nothing: ``send_mate_message`` did what the WebUI's ``message_integration`` action
       (``source`` ``mate``) already does, and promoting an upload stays the operator's
       ``POST /api/animations/promote`` (``SYNTH_MATEENGINE_PROMOTE_ENABLED``); the model can no
       longer promote an upload by itself.
   * - ``bec3127a``
     - ``core/webui_templates/synth_webui_index.html`` (the legacy single-file WebUI) and the ten
       tests that only read it (``test_ui_raycast_global``, ``test_webui_face_keys`` and the
       other ``test_webui_*`` string checks on it)
     - The sectioned shell (``synth_webui_shell.html`` plus ``sections/`` and ``res/synth_webui/js/``).
       Find it with ``git log --diff-filter=D -- core/webui_templates/synth_webui_index.html``.
