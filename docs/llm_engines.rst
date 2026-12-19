LLM Engines
===========

An LLM *engine* is what the Cortex calls to turn a prompt into a response. **Every engine is an
external endpoint**: the Core has no engine module of its own (the five that once lived in
``engines/external_engines`` were removed; see :doc:`plugin_platform/removed_code`).

.. note::

   Engines are one of the things the extension platform moved out of the Core. See
   :doc:`plugin_platform/index`.

External endpoints
------------------

An endpoint is a database row describing any HTTP service, created from the WebUI wizard with
the JSON presets in ``providers/`` or by an extension (``endpoints.add``, see
:doc:`plugin_platform/extension_runtime`). A protocol adapter
(``core/external_endpoints/adapters``) speaks to it, a bridge
(``core/external_endpoints/bridges``) wraps it, and the registry
(``core/external_endpoints/registry.py``) registers the bridge with the Cortex like an engine
(``CortexRegistry.register_instance``). See :doc:`external_endpoints`.

The protocols the Core knows are OpenAI-compatible, Gemini, Anthropic and ``custom``: the prompt
and tool renderers and the cortex bridge are built around them. Others (Harmony, Fish Audio)
are added by an extension (``protocols.provide``).

A synth set up before the removal holds its provider key in plain ``config`` rows
(``OPENROUTER_API_KEY``, ``GEMINI_API_KEY`` ...); ``core/migrations_llm_engines.py`` turns every
engine that was configured into an endpoint **with the engine's own name** at start-up, once
(``LEGACY_LLM_ENGINES_MIGRATED``), so ``BASE_CORTEX`` and the other cortex settings that name
it keep working.

Zen
~~~

Zen is an ordinary endpoint. The Zen LLM Engine is a separate container
(``synth-zen-llm-engine`` in ``docker-compose.yml``) that exposes a browser-driven chat UI as an
OpenAI-style API, and the ``official/zen`` extension registers it
(``endpoints.add``): on a fresh install it creates ``zen-llm-engine`` with the settings Zen
needs (a 300 s timeout and a ``downstream_char_budget`` of 24000, because Zen splits larger
prompts), never behind an operator who configured other endpoints (``endpoints.has_cortex``), and only
filling in what an existing endpoint lacks (``endpoints.fill``). The Core seeds, names and tunes nothing for Zen, and the SyntH
repository contains no driver code for it.

Agentic runtime
---------------

Engines take part in the Agentic Runtime without special hooks: the runtime drives every
endpoint through the same interface, and tool selection and execution are handled centrally by
the unified tool registry and the agent tool executor (see :doc:`agentic_tools`). Web-driven
endpoints such as Zen speak the standard OpenAI tool-calling API, and an endpoint can opt into a
lean agent prompt so the chat UI is not told it is in an "agentic mode"; see "Lean prompt" in
:doc:`agentic_tools`.

Choosing the active engine
--------------------------

The active Cortex engine is stored in the ``BASE_CORTEX`` configuration key and can be changed
from the Components page of the WebUI. ``get_cortex_registry().get_available_engines(cortex)``
lists what is registered. Endpoints may declare capability flags (for example vision, audio,
actions) used to pick the best engine for a task; see :doc:`cortex`.
