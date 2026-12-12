Changelog
=========

2026-12-12 - Every served VRM faces -Z; the persona knows its skin
-------------------------------------------------------------------

- Fix: a VRM 1.0 skin (``Rekku_christmas``, ``Zero``) came out of the RetroXR teleporter with its back to the room and walked backwards: a VRM 0.x model faces -Z, a VRM 1.0 one +Z, and the mod expects -Z. Karada now serves a VRM 1.0 model turned half a circle (``core/vrm_front.py``, on ``/avatars`` and ``/skins``, and the asset manifest hashes what is served, so a mod that cached the old file fetches the new one); the file on disk is not touched and a VRM 0.x model is served as it is. The VRM renderer extension (0.1.8) now finds which way a model looks by measuring it, so it works with both an old and a new Core. Checked in Godot 4.8: the Christmas and Zero skins now have their left arm on -X like Rei and Rekku.
- Fix: the persona kept describing the clothes of its profile (a black t-shirt) after the Christmas skin was put on: the skin's look is kept as state when a skin is activated, and a skin activated before that state existed left it empty. At start the Core now finds the installed skin the active model is a copy of (same SHA-256) and fills the state, without announcing a change.
- Change: every prompt carries ``[Your appearance]``: "Your appearance, from the skin you are wearing at the moment (<name>): <how it looks>".

2026-12-12 - One button style, a taller chat, phone layouts
-----------------------------------------------------------

- Change: every action button of the WebUI is a ``pill`` (Choose File included). The per-section styles (``btn-ghost``, ``primary``, ``calendar-action-btn``, ``filter-refresh-btn``, ``history-delete-btn``, ...) are gone; ``pill sm`` is the compact size, ``pill danger`` the red one, ``pill pill-accent`` the highlighted one. The menu tabs, the sub-tabs, the chat controls and the status badges keep their own look. The fallback buttons say "Add fallback" instead of a lone plus.
- Fix: the text of a highlighted button follows the accent colour's luminance (``--accent-contrast``): a white label on a light accent was unreadable.
- Change: the chat window opens at 70% of the window height (at most 75%), also when it is opened from the dock with a small saved size, and shows the newest message.
- Fix: on a phone the Skins catalog is a list of small cards and the details open in a view of their own with a back button, like Plugins; the Logs filters wrap and the log lines break instead of running off the screen.
- Fix: a failed read of the Catalog threw ``lastError is not defined`` instead of showing the error.

2026-12-12 - The avatar's eyes no longer go blank
-------------------------------------------------

- Fix: now and then the Rei avatar's eyes turned into blank cyan ovals and stayed so until the page was reloaded. A pointer or gaze value that was not a finite number made the look-at target NaN, and every later gaze step kept it NaN. The VRM renderer extension (0.1.7) ignores such values and resets a broken target to the default gaze.

2026-12-11 - Engine Configuration: one block per route
-------------------------------------------------------

- Change: Cortex, Vox, Auris, Iris and Live are each a bordered block of their own in Engine Configuration (they were separated by dividers), with an icon next to the name; the Scope Overrides are a card of their own below it, also with an icon.

2026-12-11 - Wide and narrow screens
------------------------------------

- Change: the blocks of Settings, Plugins, Engines and Persona are at most 1400 px wide and centred (``--content-max-width``), instead of stretching across a very wide screen.
- Fix: on a phone the Add Endpoint dialog was wider than the screen (a 440 px minimum) and was cut off on both sides; the Cortex engine and model selectors had fixed minimum widths of 360 and 320 px. They now shrink to the screen. The "OpenAI / Claude API" card of the provider picker draws a mark like the others.

2026-12-11 - Provider icons
---------------------------

- Change: the endpoint cards and the Add Endpoint picker draw each provider's mark instead of an emoji (Gemini, Anthropic, Ollama, OpenRouter, GitHub Copilot and xAI from Simple Icons, CC0; own small glyphs for OpenAI, Fish Audio, Harmony, Venice, Zen and the custom endpoint). ``res/synth_webui/js/provider-icons.js`` holds them; a preset's ``icon`` key picks the mark (the xAI preset now says ``xai``).

2026-12-11 - A failed vision call says why
------------------------------------------

- Fix: an Anthropic-protocol Iris engine (such as ``logfare-claude``) that got an HTTP error, or failed to connect, returned nothing without a word in the main log: the synth only reported "Iris is in error" and the cause was lost (``describe_media returned empty`` one second later). The adapter now logs a WARNING with the engine, the model, the HTTP status and the provider's error message, and the Iris bridge logs one when an adapter hands back no description.
- Fix: the Engines tab selectors stayed empty when Engines was opened before Plugins (the summary loader bailed out for lack of list containers that the tab no longer has).

2026-12-11 - Persona tab: name, avatar and accent colour move out of Settings
-----------------------------------------------------------------------------

- Change: the **Skins** tab is now called **Persona**. It holds the skins, the synth's **Name** (``SYNTH_NAME``), the **Avatar** editor (``SYNTH_AVATAR``) and the **Appearance** accent colour picker, which no longer are in Settings (the Configuration list leaves those three variables out).
- Change: each skin card shows the preview and the name with **Activate** at the right end; the details (VRM version, skin version, author, description) and the Download / + VRM / + Preview / Delete buttons are folded under a **More** that starts closed (and stays open across redraws). The "Has VRM" button is gone.
- Change: the top menu reads Home, Persona, Activity, Plugins, Engines, Settings, Logs, About; the **More** menu, when an extension contributes to it, sits right after Settings.
- Change: buttons that were the browser's grey default (Logs: Reconnect, Refresh, Download all logs, Search; Activity: Refresh; Agent: Run; the voice preview; the Save / Apply / Cancel / Reset of colour and text variables) and the action buttons of the Settings cards now use the standard highlighted ``pill`` style. Red buttons and the compact ghost buttons of dense lists are unchanged.

2026-12-11 - The trainer and the identity paragraph are prompt text, not profile text
-------------------------------------------------------------------------------------

- Change: who the trainer is (``TRAINER_NAME``) and how to reach them (``TRAINER_IDS``) now ride in the prompt every turn as their own ``[Your trainer]`` block, read from the live configuration, instead of a sentence assembled into the persona profile. A new profile is no longer seeded with that sentence; the old one saved in an existing profile can be deleted by hand, the block says the same.
- Change: the identity paragraph every SyntH shares ("You are X, a SyntH: an autonomous digital consciousness...") is the Core's text now (``SYNTH_IDENTITY_TEMPLATE``): it is put in front of the persona profile in every prompt and is no longer stored in ``SYNTH_PROFILE``, which holds only the persona's own description. A startup migration removes the paragraph and the trainer sentence from an existing stored profile and leaves the rest as it is; an empty profile is seeded from the skin's ``persona.json``.

2026-12-11 - Settings: Advanced Settings start folded
-----------------------------------------------------

- Change: the "Advanced Settings" card of Settings is folded by default behind an arrow (same look as a plugin's Advanced); the port warning and the variables appear when it is opened.
- Change: the Configuration card now says it holds every configurable variable of every plugin in one place.

2026-12-11 - Engines tab: small endpoint cards, folded by default
-----------------------------------------------------------------

- Change: each endpoint card shows the provider's icon, the name, and the ``enabled``/``disabled`` and ``probe: ...`` labels, which are now the buttons (green or red by state) in place of the Enable and Probe buttons, plus Edit and Delete. URL, capabilities, overrides, models, Test and Test Vision and the last probe time sit behind a "Details" arrow, closed by default (a card stays open across the redraw after an action).
- Change: the Engine Configuration of the selected endpoint (presets, scopes, toggles, value boxes, grammar, ``response_format`` and other keys, Save Config) is folded behind an "Advanced" arrow drawn like the Advanced section of a plugin's settings; the "Advanced / raw keys" sub-section and its wording are gone.
- Change: the blocks under each subsystem of the Engines tab ("Google Gemini / Cortex engine: ExternalCortexEngine" and the same for Vox, Auris, Iris and Live) are gone: they only repeated the endpoint cards at the top of the tab.
- Change: the "Active engine: ... (cortex: ...)" line above the Cortex selectors and the text to the right of the selectors of every route (model, engine label, state, description: Cortex, Vox, Auris, Iris, Live) are gone; the selectors themselves show the same.
- Change: the Live section of the Engines tab (and the Live scope tick) appears only while an extension has registered a Live engine; with none installed it does not exist (the payload carries ``live_available``). The scope overrides are a block of their own, one entry per line, instead of a bordered strip.
- Change: the Iris vision prompt is behind an "Advanced" arrow (same look as a plugin's), with a Reset button that puts the default text back and saves it.

2026-12-11 - The avatar skin stays in the prompt
------------------------------------------------

- Fix: the persona kept describing the clothes of the profile it was seeded with (a black t-shirt) while another skin was active, because the skin change only reached the prompt as a short-lived system event that restarts pushed out of the window. The skin in use and its look from ``persona.json`` are now saved (``AVATAR_SKIN_STATE``) and shown on every turn as ``[Your avatar]``, and the change is still announced once.
- Change: picking a model file or uploading a VRM clears the skin state (no named skin); restoring the default skin records it like any other activation.

2026-12-11 - README and docs: full pluggability, compatibility and mod.io
-------------------------------------------------------------------------

- Doc: new :doc:`extensions` page (what an extension is, repositories, mod.io, compatibility checks, publishing); README, ``features`` and ``plugins`` now describe the fully pluggable platform and link to https://mod.io/g/synthetic-heart.

2026-04-18 - Prompt Pipeline Rewrite Completed
----------------------------------------------

- Change: prompt assembly now centers on ``core.prompt_engine.build_prompt_request()`` and the typed ``PromptRequest`` model instead of treating every prompt as a single indented JSON blob.
- Add: ``core/prompt_request.py`` and ``core/prompt_renderers.py`` as the canonical intermediate representation and renderer layer.
- Add: dedicated prompt modes for chat, grillo, delivery, and live flows.
- Change: migrated engine paths now render prompts natively:

	- ``engines/external_engines/openapi.py`` via ``OpenAIRenderer``
	- ``engines/external_engines/openrouter.py`` via ``OpenAIRenderer``
	- ``engines/external_engines/anthropic.py`` via ``AnthropicRenderer``
	- ``engines/external_engines/gemini_api.py`` via ``GeminiRenderer``
	- ``core/external_endpoints/bridges/cortex_bridge.py`` via ``OpenAIRenderer``

- Change: auto-response delivery now attaches ``PromptRequest(mode='delivery')`` built by ``build_delivery_request()``.
- Change: live voice assembly now goes through ``build_live_prompt_request()`` and ``LiveRenderer``.
- Change: ``build_json_prompt()`` remains only as a deprecated compatibility alias.
- Docs: added prompt-pipeline documentation, updated prompt-related engine docs, trimmed ``.env.example`` to common operator-facing settings, and kept the advanced env catalog in ``docs/compose_env_vars.rst``.

2026-02-17 - Improvements
-------------------------

- Add: conservative, centralized runtime DB recovery that auto-creates missing tables/columns and retries failing statements on schema errors. Controlled via `DB_AUTO_HEAL` (default `1`). (see `core/db.py`, `tests/test_db_auto_heal.py`)
- Add: unit tests for DB auto-heal behavior and documentation entry in `docs/compose_env_vars.rst` and `.env.example`.
- Fix/Hardening: make X11 wait non-blocking at container startup and optionally create a placeholder socket to allow headless startup. Controlled by `SYNTH_X11_WAIT_SECONDS` and `SYNTH_CREATE_X11_PLACEHOLDER`. (see `webtop/s6-services/synth/run`)

2025-12-15 - Bugfixes
---------------------

- Fix: WebUI chat resizing regression. Made the client-side `CHAT_RESIZABLE` variable mutable and exposed the `createChatResizeHandles()` function so runtime toggling and edge/corner resizing works as expected. (res/synth_webui/js/vrm-viewer.mjs)
- Fix: Discord interface routing bug where `interface_path` parsing could pass a list as channel id, causing send failures. Correctly unpack the parsed levels to extract the channel/thread id. (interface/discord_interface.py)
