Retiring ``engines/external_engines/*``: audit
==============================================

Status as of 2026-12-01. Nothing was removed; this is what has to be true first. The five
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
     - Name to give it
     - What the endpoint does not do yet
   * - ``anthropic`` (641 lines)
     - ``ANTHROPIC_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_MAX_TOKENS``
     - preset ``anthropic`` (protocol ``anthropic``)
     - ``anthropic`` (same)
     - Nothing found. ``_MAX_TOKENS`` becomes endpoint ``extra_config``. The Core's
       ``BASE_CORTEX`` resolver (``core/config.py``) special-cases the name ``anthropic``
       because the legacy engine is "always registered"; that goes away with it.
   * - ``gemini_api`` (2,219 lines)
     - ``GEMINI_API_KEY``, ``_API_BASE_URL``, ``GEMINI_MODEL``, ``GEMINI_SEARCH_GROUNDING``
     - preset ``gemini`` (protocol ``gemini``)
     - ``gemini`` (was ``gemini_api``: stored values are renamed)
     - **Search grounding** (``GEMINI_SEARCH_GROUNDING``) is not in
       ``adapters/gemini_adapter.py``. Speech-to-text exists in the adapter
       (``transcribe_audio``) but the preset says ``auris: false``; the endpoint has to be
       created with it on. Its Live voice code is dead (the Live extension replaces it) and
       so is its ``GeminiAurisAdapter`` once the endpoint does STT.
   * - ``openapi`` (1,719 lines)
     - ``OPENAPI_BASE_URL``, ``_API_KEY``, ``_DEFAULT_MODEL``, timeout, retries, custom
       headers, manual model catalog, vision/audio/tools switches, default context and
       max tokens
     - preset ``custom`` (protocol ``openai``)
     - the engine's own name is not a provider: use ``custom``
     - Timeout, retries, custom headers and the manual model catalog are not endpoint
       fields yet (``extra_config`` could carry them; the adapter would have to read them).
       The vision/audio/tools switches are the endpoint's capability map.
   * - ``openrouter`` (1,748 lines)
     - ``OPENROUTER_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_DISABLE_TOOLS``,
       ``_SITE_URL``, ``_APP_NAME``, ``_MODEL_ROUTES``, catalog refresh
     - preset ``openrouter`` (protocol ``openai``)
     - ``openrouter`` (same)
     - **Per-model routes** (``OPENROUTER_MODEL_ROUTES``: which provider serves which
       model) have no equivalent. The site URL and app name headers exist in
       ``openai_compat.py``. ``_DISABLE_TOOLS`` is ``extra_config.disable_tools``. Its
       speech-to-text through Gemini is not carried (the Gemini endpoint does STT).
   * - ``xai_grok`` (781 lines)
     - ``XAI_API_KEY``, ``_BASE_URL``, ``_DEFAULT_MODEL``, ``_MAX_TOKENS``
     - preset ``xai_grok`` (protocol ``openai``)
     - ``xai-grok`` (was ``xai_grok``: stored values are renamed)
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

The data migration (the part that is not optional)
--------------------------------------------------

A synth whose ``BASE_CORTEX`` (or ``ACTIVE_*`` siblings: ``DSP_CORTEX`` and the like) is
one of the five names must not lose its cortex. The precedent is the SELENIUM to ZEN
migration in ``core/migrations.py``. For each legacy engine, **only if its API key is set**
and no endpoint of the target name exists:

#. create the endpoint of the table (preset values, the old base URL if it was changed, the
   old default model, ``extra_config`` from the old switches) with the key encrypted the
   way the wizard does (``core/external_endpoints/crypto.py``);
#. rewrite the stored engine names (``gemini_api`` to ``gemini``, ``xai_grok`` to
   ``xai-grok``; ``openapi`` to ``custom``) wherever a cortex setting holds one;
#. leave the old keys in place (they are harmless and let the operator go back to a
   checkout that still has the engines).

Order
-----

#. Close the two gaps that are real features: Gemini search grounding in the Gemini
   adapter; OpenRouter per-model routes (or decide they are dropped).
#. Add the openapi ``extra_config`` fields (timeout, retries, headers) to the openai
   adapter, or decide they are dropped.
#. The migration above, with tests that start from a database holding each legacy
   configuration.
#. Re-aim the four test files at the adapters.
#. Delete ``engines/external_engines/*`` (the legacy Gemini STT adapter included) in a commit
   of its own and leave its hash here, as ``CLAUDE.md`` asks; then remove the dynamic
   fallback and the ``anthropic`` special case.

Nothing in this list needs the real services except the last check: with a real key for
each provider, one turn per engine before and after.
