Retiring ``engines/external_engines/*``: audit
==============================================

Status as of 2026-12-01. The engines are **not removed yet**; the gaps below are closed (marked *done*) and the data migration exists, so what is left is the real-key check and the deletion. The five
engines are registered at start-up by ``engines/external_engines/external_engines_base.py``
(a directory scan) and loaded by name through ``CortexRegistry.load_engine``; no other
code imports them. The endpoint system (``core/external_endpoints/``, presets in
``providers/``) already offers the same providers, so a stored ``ACTIVE_CORTEX`` and its
siblings keep working if an endpoint carries the same name.

.. list-table::
   :header-rows: 1
   :widths: 14 18 18 18 32

   * - Legacy engine
     - Settings it reads
     - Endpoint that replaces it
     - Endpoint name
     - What the endpoint does not do yet
   * - ``anthropic`` (641 lines)
     - ``ANTHROPIC_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_MAX_TOKENS``
     - preset ``anthropic`` (protocol ``anthropic``)
     - ``anthropic`` (same)
     - Nothing found. ``_MAX_TOKENS`` becomes endpoint ``extra_config.max_tokens``. The Core's
       ``BASE_CORTEX`` resolver (``core/config.py``) special-cases the name ``anthropic``
       because the legacy engine is "always registered"; that goes away with it.
   * - ``gemini_api`` (2,219 lines)
     - ``GEMINI_API_KEY``, ``_API_BASE_URL``, ``GEMINI_MODEL``, ``GEMINI_SEARCH_GROUNDING``
     - preset ``gemini`` (protocol ``gemini``)
     - ``gemini_api`` (kept: nothing stored has to be renamed)
     - **Search grounding** (*done*): ``extra_config.search_grounding`` adds Google Search to the
       request (``cortex_bridge._extra_api_kwargs``, ``adapters/gemini_adapter.py``). Speech-to-text exists in the adapter
       (``transcribe_audio``) but the preset says ``auris: false``; the endpoint has to be
       created with it on. Its Live voice code is dead (the Live extension replaces it) and
       so is its ``GeminiAurisAdapter`` once the endpoint does STT.
   * - ``openapi`` (1,719 lines)
     - ``OPENAPI_BASE_URL``, ``_API_KEY``, ``_DEFAULT_MODEL``, timeout, retries, custom
       headers, manual model catalog, vision/audio/tools switches, default context and
       max tokens
     - preset ``custom`` (protocol ``openai``)
     - ``openapi`` (kept)
     - Timeout (``extra_config.timeout``) and retries (``retry_attempts``) already existed;
       custom headers are *done* (``extra_config.headers``, read by the OpenAI adapter). The
       manual model catalog is dropped (the endpoint lists the server's models). The
       vision/audio/tools switches are the endpoint's capability map (``disable_tools``).
   * - ``openrouter`` (1,748 lines)
     - ``OPENROUTER_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_DISABLE_TOOLS``,
       ``_SITE_URL``, ``_APP_NAME``, ``_MODEL_ROUTES``, catalog refresh
     - preset ``openrouter`` (protocol ``openai``)
     - ``openrouter`` (same)
     - **Per-scope model routes** (``OPENROUTER_MODEL_ROUTES``) are *dropped*: the scope
       settings choose a model per scope for every endpoint (``scope_model_override``), and
       the per-action half of the routes was never called. The site URL and app name become
       ``extra_config.headers``. ``_DISABLE_TOOLS`` is ``extra_config.disable_tools``. Its
       speech-to-text through Gemini is not carried (the Gemini endpoint does STT).
   * - ``xai_grok`` (781 lines)
     - ``XAI_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_MAX_TOKENS``
     - preset ``xai_grok`` (protocol ``openai``)
     - ``xai_grok`` (kept)
     - Nothing found.

What else names them
--------------------

* ``core/webui.py`` (``/api/components/model``): a map from engine to ``*_DEFAULT_MODEL``
  setting. After the move the model is the endpoint's ``default_model``.
* ``core/config.py``: the ``anthropic`` special case above.
* ``core/cortex_registry.py``: the dynamic fallback in ``load_engine`` that imports
  ``engines.external_engines.<name>`` for a name nobody registered.
* Four test files (1,462 lines): ``test_openrouter_engine``, ``test_gemini_multimodal``,
  ``test_xai_grok``, ``test_openai_instructions_verbose``. They test the old classes; what
  they check about the *behaviour* (multimodal parts, tool rendering) has to be re-aimed at
  the adapters, not just deleted.

The data migration (done)
-------------------------

``core/migrations_llm_engines.py``, run at start-up (``migrate_legacy_llm_engines``). The
endpoints are named **exactly like the engines**, so ``BASE_CORTEX`` and its siblings need no
rewrite. For each legacy engine whose API key is set (``openapi``: whose address is set; the
environment wins over the ``config`` table), and only if no endpoint of that name exists, it
creates the endpoint with the key encrypted the way the wizard does, the old base URL if it was
changed, the old default model (written directly, not through ``set_default_model``, which would
overwrite the model of every scope) and the options as ``extra_config``. It runs once
(``LEGACY_LLM_ENGINES_MIGRATED``), so an endpoint the operator deletes later is not brought
back. The old rows stay. A non-empty ``OPENROUTER_MODEL_ROUTES`` is reported in the log.

Until the engines are deleted, an engine and its endpoint share a name in the cortex registry;
the endpoint registers later and wins.

What is left
------------

#. With a real key for each provider: one turn per engine through the endpoint, before and after
   (the one step that needs the real services).
#. Re-aim the four test files at the adapters.
#. Delete ``engines/external_engines/*`` (the legacy Gemini STT adapter included) in a commit
   of its own and leave its hash here, as ``CLAUDE.md`` asks; then remove the dynamic fallback,
   the ``anthropic`` special case and the model map in ``core/webui.py``.
