Manual Test Checklist
=====================

Things the automated tests cannot establish. Every item below was exercised only against
fakes (fake servers, fake libraries, real extension processes), never against the real service
or in a browser. It covers the whole platform plan, from the first milestone to the last
piece built, and it is **kept up to date as work lands**: when something is built that only a
person can check, it is added here in the same change.

Status as of 2026-12-07. Items marked **new** came with the Discord, duplex-audio and Gemini Live
work; the Rift Vessel section holds the RetroXR and Minecraft extensions, the frameworks, the
Karada ``avatar_*`` rename and the split API calls; the rest is older. Use a **test** Discord bot and server and a test
Gemini key, never the real ones.

Reminders before you start
--------------------------

#. On GitHub, in the official plugins repository, set the **secret** ``SYNTH_PUBLISHER_KEY``
   (base64 of ``~/.config/synth/publisher.key``) and the **variable**
   ``SYNTH_CORE_REF`` (``refactor/plugin-system``). Without them the release pipeline cannot
   sign or build, and a fresh install has nothing to download.
#. Nothing is pushed yet, in either repository. The image clones the plugins repository's
   ``develop``, which has none of the extensions' newest commits until you push it.
#. Rebuild the Docker image (``docker compose build``) to see any WebUI change: the frames,
   the Persona tab (Skins), the store's dialogs and progress bar were never looked at in a browser.
#. ``official/discord`` and ``official/gemini_live`` are **not defaults**: install them from
   Plugins > Catalog (Discord is fetched by the migration if the old interface was in use).

Platform
--------

#. A crashing extension restarts with backoff and does not touch the Core; a hostile one
   cannot read ``.env``, open the database or import ``core`` (it is tested with real hostile
   processes, but **the dedicated-user sandbox, ``tests/test_extensions_privileged.py``, needs
   root and has never run**: run it once).
#. An extension that asks for a capability it did not declare is refused; one that was not
   granted is refused; revoking a grant stops it at the next call. Installing grants
   nothing: the permission question is an in-app dialog, not the browser's own box.
#. ``SqlStorage`` (the extensions' storage) against **MariaDB** and **PostgreSQL**: an
   extension writes, reads and loses nothing across a restart. Only a fake was used.
#. The latency of the process boundary on the real machine (the measured 0.2 to 0.4 ms per
   turn was on a laptop with in-memory stand-ins): a normal conversation does not feel slower.
#. ``EXTENSIONS_ENABLED`` is on by default: the Core starts, and works, with **no extension
   installed** (a development folder, an empty data volume).

First start and migration
-------------------------

#. Fresh install (empty database, empty data volume, network on): the first start downloads
   the defaults from the official repository (``latest-develop``) and switches them on, granted
   what they declare: ``synth_stage``, ``synth_dashboard``, ``openai_api``, ``fluxer``,
   ``telegram_bot``, ``zen``, ``protocol_harmony``, ``protocol_fish``, ``vox_kitten``,
   ``auris_vosk``. With no network the step is retried at the next start and the Core still
   runs.
#. The Engines tab lists the voice engine ``kitten``, the hearing engine ``vosk`` and the
   cortex endpoint ``zen-llm-engine`` without anyone adding them (a fresh install keeps its
   Zen endpoint although the local engines created theirs first). The first spoken reply
   downloads the KittenTTS model (about 25 to 80 MB) and is heard; a voice note you send is
   transcribed.
#. Update an installation that used the old plugins, then start it. Old settings carried
   over: ``BOTFATHER_TOKEN``, ``TELEGRAM_*`` and the login session, ``FLUXER_*``, the old
   ``OLLAMA_*`` become the extensions' settings; features that were never on stay off, and an
   old component that was switched off is not fetched. Run it **twice**: the second start
   changes nothing.
#. Stored paths and keys renamed at startup (only unit-tested with fake cursors, never on a
   real database): ``ollama_serve/`` to ``openai_api/``; ``matrix_chat/...``,
   ``MATRIX_CHAT_*`` and the trainer id to ``matrix``; live-voice history ``discord_live_*``
   to ``live_*`` (**new**). Old conversations still show up.
#. Gemini Live (**new**): an old installation that had ``LIVE_CORTEX`` set to a Live engine
   gets ``official/gemini_live`` fetched, with ``GEMINI_API_KEY`` and the ``LIVE_*`` options
   (affective dialog, proactive audio, thinking level and budget); one with only a Gemini key
   for the LLM, or ``LIVE_CORTEX`` left on ``Default``, gets nothing installed.
#. Radio: the old ``radio_activity_log`` rows are **not** carried over (the last 40 remarks
   start empty); check nothing else of the old plugin is expected.
#. SearXNG is its own container (``synth-searxng``, started by ``docker compose up``); a
   stored ``SEARXNG_URL`` of ``http://127.0.0.1:8888`` is moved to it. (Node.js is no longer fetched
   at Minecraft's first start: the Minecraft extension has it installed with it.)
#. The image no longer has S6: ``tini`` is PID 1 and ``container/entrypoint.sh`` starts the
   Core. Stop, restart and ``docker logs`` behave.
#. Zen: no endpoint is seeded by the Core; the extension registers its own, and an
   installation with no endpoint at all shows the explicit "no cortex" message.

Plugins, store and the WebUI
----------------------------

#. Plugins > Installed, Catalog and Repositories. Catalog lists Available before Installed;
   install, update and remove one extension; Roll back names the version and appears only
   after an update; Turn off is only the toggle of Installed; the red **Uninstall** is in the
   detail pane of every extension-backed plugin. Repositories lists, adds and removes
   repositories (a development folder is one too); the official one shows as *built in* and
   cannot be removed; an untrusted one asks for confirmation in an in-app modal.
   A repository card shows only a **Signed** tag, not the key: **Edit** opens the full values,
   the publisher key included, and saves them only if the repository still answers with them
   (otherwise it stays as it was).
#. Changelog and versions (**new**): open an extension in the Catalog: its details have a
   **What is new** block with the version, the date and the notes of its newest releases
   (an extension installed from a repository that has gone away still shows its own). In the
   plugins repository, change a file of one extension and push **without** touching its
   ``[[changelog]]``: the pipeline stops at *Check the versions were bumped* (red run, the
   reason and what to do in the run summary). Add an entry on top with a higher version and
   push again: it publishes, the Catalog offers **Update**, and on mod.io the notes are the
   file's changelog and the page's "What is new". A run with only a rebuild (nothing changed)
   passes and does not warn about "other bytes".
#. Plugins > Installed (**new**): the list on the left is the same width and look as the
   Catalog's (about 220 to 340 px, no draggable divider, no frame around the details), also
   if you had dragged it narrow before (the saved width is forgotten); the page scrolls as a
   whole; on a phone-width window it shows the list, then the details with the back button.
#. **Refresh** (**new**): Catalog and Repositories, on Plugins and on Skins, have a 🔄
   button that reads the repositories again (push a new release, press it, the new version
   shows). They also refresh by themselves after an install, update, remove, roll back, or a
   repository added or removed, with no manual reload.
#. Skins > Catalog (**new**): each skin shows its picture as the list icon and large in its
   details (a click zooms it), as the Persona tab does; **Miku** (whose preview is 4.3 MB in the
   package) shows as well as **Riko**; an installed skin keeps its picture.
   The pictures come from the repository's signed index, so the release must be **built
   again** with this Core first (Actions > publish > Run workflow on ``develop``, then Refresh):
   a skin that is not installed shows the logo until the published ``synth-repo.json`` lists
   ``<Skin>-preview.png`` for it. An installed skin shows its own package's picture at once.
#. Install and Update show a progress bar with the percentage. A plugin with
   ``screenshots/`` shows them in the catalog before install (a click shows one large).
#. An update is offered once and goes away after it is done (a bug offered it for ever).
   **Update all** counts the plugins with an update, and a failing one does not stop the
   others; each plugin has its own update button beside its switch.
#. Settings > Extensions > **GitHub access token**: with a private repository's release, an
   install works with the token and fails with a message naming where to enter it without.
#. The authors show in the plugin detail. The extension menu is called **More**, before
   **About**, and closes the collapsed menu when an entry is chosen.
#. Extensions' windows in the three slots: Activity and Logs sub-tabs, and the More menu.
   A frame (Stage, Dashboard) sits under the top bar, **hides the chat window and the
   minimized-windows stack**, and its close button is at the bottom-left. The Dashboard's
   ``prompt``/``confirm`` work inside it.
#. Activity > Queue (**new**): the turn being processed appears only once, as the card under
   *Running now* (not again in the list below); expand that card and **scroll with the mouse
   wheel** to the bottom, inside a long block and over the whole panel, while the queue
   refreshes every 3 seconds: the position is not lost, and the search box and priority filter
   stay at the top while you scroll. With one message waiting behind it, the list shows
   that one only.
#. Activity turn cards: one expandable card per turn, live in Queue and then in History; the
   card says **Done** (highlight colour) or **Error** (red) and, for a turn with no reply,
   says why (engine and reason, or that the model was not asked).
#. Add External Endpoint: the **OpenAI / Claude API** button with its provider dropdown fills
   protocol, address, name and key hint; Gemini and Harmony keep their own buttons.
#. The plugin guide text is readable (it was made smaller).

#. **Update arrow, permission shield and the permissions switches** (Plugins > Installed): an
   extension that is up to date shows **no** arrow and, once everything it declares is allowed,
   no shield (both used to show on every extension: the ``hidden`` attribute lost to the CSS).
   Install an extension and decline its permissions: it is still listed (red LED, "waiting for
   permissions") with the shield; click it, the pane has **Permissions**, one switch each with
   what it means, **Allow all**, and **Apply**: the extension restarts and works, the shield
   goes. Switch one off and Apply: that call is refused at once. An extension that crashed at
   start (Telegram bot without ``config`` and ``log``) is in the list with its error.
#. **Plugin detail cards** (Catalog, Installed and Repositories, desktop and phone width): the same
   look in all three. A hero with the icon, the name, the id and badges (installed version, update,
   experimental, default, repository; in Installed also Running / Off / Failed, Extension or Core
   component, the category); the main button in the highlight colour; the facts as small tiles;
   "What is new" as a timeline; Permissions as a card; a red Uninstall at the end. Repositories are
   cards with Trusted / Signed badges, the offered count and Remove; the add form is a grid. Check
   nothing overflows, and the text stays readable on the light and the dark skin.
#. **A setting that restarts the extension** (``restart = true``: Telegram bot token, Discord
   token, Fluxer and Matrix connection settings, the OpenAI API port): change one on the
   extension's settings; about two seconds later the log says "a setting changed, restarting"
   and the extension is running again with the new value (a wrong token: the log says Telegram
   refused it, a right one: it connects). Change two of them in a row: one restart. A setting
   without the flag (a voice, a language) does not restart anything.
#. **Settings, Advanced and the guide on an extension's page** (Plugins > Installed, open each
   one: Telegram bot, Telegram, Discord, Fluxer, Matrix, OpenAI API, Radio host, Weather, Minecraft,
   Home Assistant, agpeer, Gemini Live): every ``[config.KEY]`` of the manifest is listed, also the
   ones the extension never read; the tuning ones (timeouts, ports, addresses, limits) are under a
   collapsed **Advanced** heading, the everyday ones above it; the extension's own ``guide.md``
   (rendered Markdown) is at the bottom, and its keys are the ones named in the settings (the
   Telegram bot guide says ``BOTFATHER_TOKEN``). Numbered steps (Discord, Matrix) and bullet lists
   each sit on their own line, with the number or bullet in the highlight colour. The Guide, Settings,
   Permissions and Registered actions are boxes with a larger title in the highlight colour; the
   actions are tags.
#. **An installed extension is listed at once, with its state** (Plugins > Installed): install
   Minecraft (or any extension that takes a while to start): it appears in the list within a
   second with an orange **Booting** badge, the page does not wait for the process, and the badge
   becomes **Running** (green) by itself. Off is grey, waiting for permissions and failed are
   red, restarting is orange. Minecraft and RetroXR are under the **Vessels** heading, the
   interfaces under **Interfaces**. Minecraft starts (it declares its ``aiohttp`` library) and its
   default skin is the one at ``minecraftskins.com/skin/24229347/rei/`` (a direct image address
   is still needed there: that page itself is not an image).
#. **Commands work in every chat** (WebUI chat): type ``/help`` (and ``/status``): the same
   answer as in Telegram, from the central command list, with no Telegram involved.
#. **The whole prompt of a turn** (Activity > Turns, open a card): a **Prompt** section holds
   what was really sent to the model, one block per call, each collapsed and readable in full.
#. **Every installed extension can be switched off, not only uninstalled** (Plugins > Installed):
   Telegram bot, Discord and the others have the switch, also when they are idle (no token) or
   crashed. Off: the process stops, the LED goes grey, the entry stays in the list; on: it starts
   again. **A token saved while the extension runs** (Telegram bot, Discord, Fluxer) is picked up
   within about 5 seconds, no restart: the log says it is idle until it is set, then it connects.

Skins
-----

#. Persona (Skins) has the same Installed / Catalog / Repositories tabs as Plugins; the Catalog shows
   skins only. Install **Riko** and **Miku** from the catalog: they appear in the skin list,
   turn off and uninstall remove exactly their folder, a skin you made yourself is never
   touched, and **Rei** and **Zero** cannot be deleted. The start-up sync restores an
   installed skin on a fresh image.
#. Skin renderers (**new**): each skin in the catalog shows *Works with vrm*. On an instance
   **without** the VRM renderer (uninstall it first), install **Riko**: the renderer is installed
   with it (the install result lists both), it is granted its permissions without asking, and
   the avatar appears in the home page after a reload. With the renderer already installed,
   installing a skin installs nothing else.
#. ``official/skin_miku``: its ``readme.txt`` forbids redistribution of the model. **Decide**
   whether it stays in the public repository.

Interfaces
----------

#. **Telegram bot and userbot**: text, media, threads, aliases, a call. After the caller
   hangs up the phone does **not** ring back. A spoken reply that reaches Telegram outside a
   call arrives as a **voice note** (ogg/opus), not as ``vox_*.wav``, on both (needs
   ``ffmpeg``). Calls through py-tgcalls were never run against a live Telegram call.
   **Forwards**, on both: forward a text, a photo and a voice note from another person (the
   reply names them and does not treat it as your words), forward your own old voice note
   (it is understood as an earlier message, not said now), and send a voice note with the
   caption "transcribe this" (the audio is material, not you speaking). Hidden-origin
   forwards keep the name Telegram shows.
   **Replies to media**, on both and on Discord: in a group, reply "what is that?" to
   another person's photo that the synth never saw, mentioning the synth: it describes the
   photo; reply to a voice note and it answers what was said; reply to a sticker or a PDF.
   Then quote that same message again later: the quote says what was in it. A reply to a
   huge file (over 10 MB) is answered without it; a reply to a song or a GIF brings nothing.
   On the radio extension, ask about the show on air and what was said earlier: the earlier
   broadcasts come back as memories.
#. **Document skill** (``official/document_skill``): on a fresh install it is installed by
   default; on an existing synth it appears after the start-up migration (unless the plugin
   was off). Send the synth a PDF and a DOCX with numbered chapters and ask for each chapter's
   text; the answer must carry the chapters, and a path outside what the synth may read must
   be refused before the extension is called. With a PDF that has **bookmarks** the chapters
   are the bookmarks. Ask it to **read a PDF on the avatar** with the stage open: the avatar
   speaks part after part without overlap, "stop reading" stops it, and with the stage closed
   it ends by itself. A reading with several chapters **stops after the first chapter and
   asks** whether to go on (also after about 6,000 characters inside a long chapter): say yes
   and it continues from where it stopped. Switch ``DOCUMENT_READ_CONTINUOUS`` on in the
   extension's settings (it is off, and marked unsafe) and the same request reads on without
   asking. Ask for **one voice message per chapter** in a chat: each arrives as a
   voice message (the avatar reading needs the grants ``voice.synthesize`` and
   ``voice.play``; check they were given).
#. **Weather** (``official/weather``): with a place set for the synth the prompt carries a
   ``[Weather]`` block (check it in the next trace); with no place it carries none. Turn on the
   daily report, set the **chat** to your Telegram path (or just ``telegram``) and the time to
   two minutes ahead: the synth writes to that chat once, not again after a restart the same
   day. Leave the chat empty: nothing is sent and the log says no destination is set. After the
   update an old synth shows the extension installed with its old time and chat, and the old
   daily event is gone from the calendar.
#. **Voice messages versus audio files**, on Telegram (bot and userbot), Matrix (Element) and
   Discord, in the **official clients**: a spoken reply shows the voice player with its
   **length** (not 0:00, not a file with a play button; Discord shows the waveform too). Ask
   the synth to send an **mp3 track** as a file: it stays a file with a name, on all of them.
   Discord is the least certain (discord.py has no call for it; the extension builds the
   request): if it shows a file, read ``voice message not accepted`` in the log. On a model
   that sends a ``.xyz`` to an interface that declares ``media_extensions``, the next prompt
   carries the "was not sent: this chat only takes ..." drop (no interface declares it yet).
#. **Fluxer** and the **OpenAI API server** (``/v1/models``, ``/v1/chat/completions``,
   ``/v1/completions``, SSE, the optional bearer key). No Ollama route answers any more.
#. **Matrix** against a real homeserver: login by password and by token, room and thread
   replies, files, the trainer, the avatar.
#. Nothing named after one interface leaks any more: after the Core's name clean-up check
   a message round trip, ``/commands`` and wake/sleep phrases on **each** interface.

Extension users under rootless Docker (**new**)
------------------------------------------------

On a server whose Docker is rootless (the .42 is): ``docker exec synth cat /proc/self/uid_map``
shows ``1 100000 65536``.

#. After the update every installed extension starts (``[extensions] ...: running``): no
   ``[Errno 22] Invalid argument`` on ``/config/extensions/data/...``.
#. ``/config/extensions/uids.json`` holds ids between 55537 and 65536, and each data folder is
   owned by its extension's id (``ls -lan /config/extensions/data/official``).
#. An extension cannot read ``/app/.env`` or another extension's data folder (the dedicated
   user works inside the namespace too).

Discord (**new**: the extension replaces the built-in interface)
-----------------------------------------------------------------

Use a test bot and a test server. ``official/discord`` was only tested against a fake
library and fake voice client.

#. Install ``official/discord`` (or let the migration fetch it if the old interface was in
   use). ``DISCORD_BOT_TOKEN``, ``DISCORD_BOT_USE_SYNTH_AVATAR`` and the old trainer-only
   voice flag (now ``DISCORD_VOICE_TRAINER_ONLY``) carried over; the bot comes online.
   A token that was never set does not install anything.
#. Text: a server channel, a thread (it repeats its id in the path), a direct message, a
   reply, a file in and out, a reaction, the typing indicator, the names and the avatar.
   Old stored ``discord_bot/...`` conversations still appear.
#. Voice: ``join_voice_discord`` and ``leave_voice_discord``, ``/leave``, the SyntH hears you
   (DAVE decryption, the resilience patches for discord-ext-voice-recv) and **answers aloud**
   through the classic call path (hearing, a normal turn, speech). Joining is limited by
   ``DISCORD_VOICE_TRAINER_ONLY``. Leave and rejoin, and a call that runs more than ten
   minutes.
#. A video request degrades to audio (Discord offers bots no video).

Calls and Live voice (**new**)
------------------------------

#. A classic call on the WebUI: the pick-up sound, the "tu-din" after you stop speaking, a
   normal reply spoken by Vox, the hang-up tone; in a video call the pop-out is the webcam and
   the face looks into the camera. She does not hear herself while she speaks.
#. **Gemini Live** (``official/gemini_live``, never run against the real API). Install it,
   paste a test Gemini API key, choose **gemini_live** as the Live engine (Engines > Live)
   and turn on ``CALL_LIVE_ENGINE_ENABLED``. Then, in a Discord voice channel:

   * the SyntH greets once and hears you, answers in the model's own voice, and a turn you
     interrupt stops her at once (the queued audio is dropped);
   * she calls a tool (send a message, search memory) and the call goes on while it runs; a
     failing tool is told to the model and does not hang up;
   * the conversation reaches the chat history (``live_...``), memory, and a **diary entry
     when the call ends**; a text sent to the same chat during the call is forwarded to her;
   * a call longer than ten minutes **reconnects by itself** (look for the
     ``reconnecting`` and ``connected`` lines in the log) without the call dropping;
   * with no key, a wrong key or no network, the call stays a **classic call** instead of
     failing;
   * speech detection ``manual`` (default) and ``server`` both work; affective dialog and
     proactive audio switch to the older 2.5 model;
   * known gaps: the avatar's mouth does not move in a Live call (Karada takes a file, not a
     stream), and context lines are held only while the model is generating, not while the
     channel is still playing.
#. Discord plays the model's voice as it arrives (``official/discord`` 0.2.0, ``stream=True``,
   ``call.stream``, ``call.flush``): the voice is **not choppy, not too fast or slow** (24 kHz
   mono converted to 48 kHz stereo) and a barge-in cuts it at once. Other interfaces'
   calls are unchanged: Telegram and the WebUI do not announce streaming and stay classic.

Extensions that were Core code
------------------------------

#. **Radio host** against a real AzuraCast station with a model and a voice engine: it
   speaks between tracks, the Radio window in Activity shows the last remarks with replay,
   the radio status reaches the prompt when you ask about the radio, ``ffmpeg`` is present.
#. **Dashboard** window in the More menu: a card per installed extension (running first, off
   ones dimmed) with the statistics it publishes, and a "SyntH" card with the Core's own.
   Install or remove an extension and its card appears or goes within 10 seconds; the period
   (today, 3 days, 7 days) changes the numbers. Grant it ``extensions.list``,
   ``stats.read`` and ``web.routes`` after updating it (Plugins > Store), otherwise it is empty
   or says it could not read the overview. It no longer edits settings (Settings tab does).
#. **Catalog**: with several updates available the top right says "N updates available" and
   shows **Update all** in the highlight colour next to Refresh; pressing it updates only that
   list (plugins in Plugins, skins in Skins). After updating **OpenAI API** (or any
   extension) from the Catalog, Installed no longer shows its update arrow.
#. **Interface icons**: Telegram, Matrix, Discord, Fluxer and the others are listed in Plugins >
   Installed with the icon of their package, not the SyntH logo. **Mate Engine Integration**
   is under *Interfaces*. Stage's settings drawer has no "Open classic WebUI" button
   (rebuild the Stage release for it).
#. **Legacy LLM engines migrated to endpoints.** On a synth that had a provider key in Settings
   (Anthropic, Gemini, OpenRouter, xAI or an OpenAPI address), after the first start with this
   version: Engines lists an endpoint of the same name, the cortex that was active still
   answers, and one turn through each provider works (with Gemini also a voice note if Auris
   used it, and search grounding if ``GEMINI_SEARCH_GROUNDING`` was on). The log says "Legacy
   LLM engines are endpoints now". Delete one of those endpoints and restart: it does not come
   back. Only then are the old engines deleted.
#. **Scarlet-Raine's repository** (``synthetic-heart-raine-plugins``): create the GitHub
   repository (``XargonWan/synthetic-heart-raine-plugins``, then transfer it), push ``develop``,
   set the secret ``SYNTH_PUBLISHER_KEY`` (the key in ``~/.config/synth/raine-publisher.key``,
   base64) and, if the Core is not on ``develop`` yet, the variable ``SYNTH_CORE_REF``; the
   *publish* workflow must go green and create the release ``latest-develop``. Then, on a fresh
   SyntH: Plugins > Repositories lists ``scarlet-raine`` (removable), the Stage and the
   Dashboard are in its Catalog but are **not** installed on their own (only the official repository
   has defaults: the Core ignores the flag elsewhere). On a synth that had
   them from the official repository: after the update they are the same extensions under the
   id ``scarlet-raine/...`` (settings, data and permissions kept), updated from that repository.
   Remove the repository and restart: it does not come back. The official repository must
   stop offering the Stage and the Dashboard only **after** this works (push it second).
#. **Adding a repository from the WebUI**: Plugins > Repositories, address
   ``https://github.com/XargonWan/synthetic-heart-raine-plugins`` (or ``github:XargonWan/...``), tag
   ``latest-develop``: the label of the field says *Release tag*, the repository is added and listed as
   ``github:...@latest-develop``, and its extensions appear in the Catalog. With an empty tag and no
   ``latest`` release the error says which tag it looked for and where to change it.
#. **Skin pictures after the release is rebuilt** (push the Core, then run the plugins
   repository's *publish* workflow): both Riko and Miku have their picture in the Catalog,
   also after uninstalling them. The build log must not say "WARNING: the preview ...".
#. **Synth Stage** loads from its extension at ``/stage/``, with avatar, chat and voice.
#. **Harmony** and **Fish Audio** endpoints: add one from the wizard, list models and
   voices, add a Fish voice by its URL, synthesise a sentence, check the Vox and Auris
   engines that use them (they run from worker threads).
#. **KittenTTS and Vosk** (default): the voice picker lists Bella to Leo, a reply is heard,
   a voice note is transcribed, ``ACTIVE_VOX_ENGINE`` and ``KITTEN_VOICE`` kept their old
   values. The image grew by about 235 MB.
#. **Facial expressions** are part of Karada now: the ``[em_NAME:INTENSITY]`` tags move the
   face, nothing happens when nobody watches, and disabling a plugin no longer turns the
   face off. The server-drawn face in a call follows the Karada face and no longer shakes
   its head by itself.
#. **Bio profiles are learned** (the Debrief plugin ``debrief_situational_notes``, same call
   as the notes): tell her in a normal chat something lasting about yourself ("I work as a
   nurse", "I can't stand coriander"), wait for the turn to end, then open the People tab
   (or ask for ``bio_full_request``): the sentence is under *information*, the taste under
   *likes* / *not_likes*, and after a warm or a tense exchange her feeling towards you
   changes. Say the same thing again: nothing is added twice. Say something in confidence:
   nothing is filed. Check that her own ``bio_update`` still works right after (the Debrief
   write does not start the one-hour wait) and that a private profile stays private.

Rift Vessel
-----------

#. **The avatar is the VRM renderer extension** (chat page): on a fresh install
   ``official/vrm_renderer`` is among the defaults; on an existing one it is fetched at the next
   start (Plugins > Installed, with its permissions *Draw the avatar inside the chat page*,
   *Serve its own web pages*, *Be opened from its own web address*: allow them). Reload the chat
   page: the avatar loads, blinks, speaks with the lips moving, plays the animation of each state,
   reacts to a tap; the pop-out window and a video call's camera work; the browser console says
   ``[renderer] official/vrm_renderer (vrm) loaded``. **Switch it off** (or uninstall it) and
   reload: the stage disappears, the chat still works, the RetroXR mod still follows Karada.
   Reinstall: after a reload the avatar is back. With it still starting, the stage waits up to a
   minute without a "Summoning" screen. RetroXR needs it (installing RetroXR installs it).
#. **``/rift`` command** (any chat, WebUI included): ``/help`` lists it under *From components*;
   ``/rift status`` names the worlds; ``/rift join minecraft`` enters the world (``/rift join``
   alone when only one is on); ``/rift logout`` leaves it. A world whose extension is still
   booting is named with the available ones, not entered. The old ``/vessel`` name is gone.
#. **Component commands** (any chat, WebUI included): ``/help`` lists ``/diary``, ``/block``,
   ``/unblock``, ``/block_list``, ``/purge_map``, ``/task``, ``/vox``, ``/auris``, ``/iris`` and
   ``/live`` under *From components*, each with its usage; ``/diary 3``, ``/block_list`` and
   ``/vox`` answer as before (``/purge_map 3`` now reports how many mappings it removed). An extension
   with the ``commands.register`` capability that registers ``/ping`` makes ``/ping`` answer on
   every interface for the operator only, and ``/ping`` disappears when the extension stops.
#. **Command levels:** ``/cortex zen-llm-engine gemini`` switches to that engine and to the only
   model with ``gemini`` in its name (with two such models it lists them instead);
   ``/cortex llm_provider/zen-llm-engine/<model>`` names all three levels; ``/vox``, ``/auris``,
   ``/iris`` and ``/live`` take ``<engine> <model>`` (or ``<engine>/<model>``) the same way, and
   ``/vox list`` shows every engine with its models.
#. **Discord ``/leave``** (with the extension at 0.2.9): typed by the operator in a server channel
   while the SyntH is in that server's voice channel it leaves it; typed by anybody else it does
   nothing (the Core refuses it) and ``/help`` lists it under *From components*.
#. **RetroXR is an extension** (``official/retroxr``, experimental): install it, switch on the
   Rift Vessel **and** Goals, and in RetroXR use the mod built on 2026-12-07 (it connects to
   ``/x/official/retroxr/ws/rift``; the old ``/api/vessel/retroxr/ws`` no longer exists). The
   mod is built and installed as ``~/retroxr/mods/xenu.synth_rift.zip`` (the previous zip is
   ``xenu.synth_rift.zip.bak-2026-12-07``). Switch the Summoner on and check, in this order:
   she enters (a visit shows under RetroXR in Activities, once); she speaks aloud (**you hear her
   voice in the headset**: it was announced at an address that did not exist until 2026-12-08) and in
   writing, in sentences, with her face following her words; the player's voice from the mic
   becomes a chat line (a clip is now limited to about a dozen seconds); walk away, switch the
   Summoner off by leaving the room and come back inside the grace: the session resumes; ``forget``
   in the pod's menu clears the chat; she picks up, hands over, follows, explores and sets
   herself an aim, and her old aims are still there (same scope as before). Not tried against
   the real mod by the author: ``tests/rift_harness.py`` was rewritten for the extension but
   could not be run here (the mod is not a folder in the RetroXR checkout).
#. **A VRM 1.0 skin in RetroXR** (2026-12-12): activate ``Rekku_christmas`` (or ``Zero``, both VRM 1.0)
   in Persona, step into the teleporter: she comes out facing the room, walks forward and turns
   towards you like Rei does (it was back to the room and walking backwards). In the chat page the
   same skin faces the camera (VRM renderer 0.1.8). The mod's cached copy of the old file is
   replaced by itself: the asset manifest's hash changed.
#. **The persona knows its skin** (2026-12-12): after a restart with the Christmas skin on, ask how
   she is dressed: she answers with the red velvet dress, not the profile's old outfit
   (``[Your appearance]`` is in every prompt).
#. **Minecraft is an extension** (``official/minecraft``): on an installation that visited Minecraft
   (a chat history under ``vessel/minecraft``) or whose server address was changed, the first start
   fetches it (Store bar: "Downloading node 22.x", then the bridge's packages), carries the
   ``MINECRAFT_*`` settings over (check them in the extension's settings; ``MINECRAFT_SKIN_FILE``
   is not carried: set ``MINECRAFT_SKIN_URL``) and an installation that never used it gets nothing.
   With a real server (``online-mode=false``): ``vessel_connect`` offers ``minecraft``; she enters
   (the bridge starts on demand; ``bridge.log`` is in the extension's data folder), moves, mines,
   crafts, builds a base, and her old goals, bases and the Ender Dragon quest are still there (same
   scope). Check the skin with ``MINECRAFT_SKIN_URL`` and that changing it while she is in applies
   at once; ``MINECRAFT_BRIDGE_RUN_AT_START`` starts the bridge at boot; stopping the extension
   stops the bridge and leaves no Node process; uninstalling it removes ``<root>/runtimes/node``
   if nothing else uses it. ``/minecraft provision`` is gone. Not tried against a real server by the
   author (fake bridges only).
#. **Minecraft migration, the cases that must not install anything**: on a synth with no
   ``vessel/minecraft`` history and the server address untouched (``127.0.0.1`` / ``44383``), the
   first start does not fetch ``official/minecraft`` and Node.js is not downloaded. Change only
   ``MINECRAFT_SERVER_HOST`` and restart: now it is fetched and the new address is in the
   extension's settings. A synth whose history is under ``vessel/minecraft`` but whose
   ``PLUGIN_ENABLED__minecraft`` was off gets it installed but **off**.
#. **Goals tab and debrief work for every world**: with the Vessel in Minecraft *and* in RetroXR,
   the WebUI Goals tab lists the active aim of each, with the world's own group; finishing a visit
   writes the debrief of the newest active vessel goal, not only a Minecraft one. A world that is
   neither (a test connector) shows its goal too. The old skin route (``/api/vessel/minecraft/skin.png``)
   answers 404; the skin comes from ``MINECRAFT_SKIN_URL`` only.
#. **Vessel connector calls** (``vessel.activity``, ``vessel.supersede_beats``, ``vessel.settings``,
   ``vessel.forget_chat``): in Minecraft and RetroXR the visit appears once under Activities, an
   older pending idle/will beat is replaced by the newer one (no two beats about the same moment in
   the queue), a change of the extension's settings reaches her within about 10 seconds without a
   restart, and "forget" clears that world's chat only. ``goals.set_plan`` / ``set_step``: ask her
   to re-plan an active goal and move to step 2; the goal shows the new steps and current step.
#. **The split endpoint/interface/call APIs on the Core's side** (this branch bumped zen 0.1.3,
   vox_kitten 0.1.3, auris_vosk 0.1.3, openai_api 0.1.3, telegram_bot 0.1.6, telegram 0.1.6,
   discord 0.2.5): update each from the Store and check the version shown; then one turn each:
   Zen (the default endpoint is added once and *not* again when another endpoint exists,
   ``endpoints.has_cortex``; its model list fills), Kitten (a spoken reply), Vosk (a voice note
   transcribed), OpenAI API (``/v1/chat/completions``, SSE and ``/v1/models``), Telegram bot,
   userbot and Discord (text, a reply to a photo, a call that is picked up and answered). The log
   has no "unknown method" or "unknown call" line from the gateway. Changing an extension without
   bumping its version makes the *check-release* job fail: try it once on a branch.
#. **The exploration module moved** to ``synth_sdk/exploration.py`` (shared by Minecraft and the
   extensions): a Minecraft walk (``explore``) still ends with one ``explore_done`` event.

#. **Karada payloads renamed** (``vrm_*`` to ``avatar_*``): open the classic WebUI and talk to her: the
   avatar loads (``avatar_model``), moves between states (``avatar_animation``), moves her mouth and
   expressions (``avatar_face``, ``avatar_expression_*``) and the model upload/switch still works. In
   RetroXR (with the mod built on 2026-12-07) she still follows the same states and her face reacts.
   An older mod, or any client of ``/api/karada`` written against the old names, must be updated.
#. **Frameworks** (``[[requires.runtimes]]``): ``official/minecraft`` is the first to declare one
   (Node.js 22). Installing it, the Store's bar names "Downloading node 22.x" and the extension
   starts with ``SYNTH_RUNTIME_NODE`` set; uninstalling the last user removes ``<root>/runtimes/node``.

#. **The Vessel consults what the world knows** (still an evolving design): in Minecraft, ask her to
   look something up (``vessel_minecraft_lookup_knowledge``, for example "iron ore, stone pickaxe"):
   she gets short notes, each saying where it came from (``wiki``, ``web``), the first time live and
   the next from the cache (``<data>/vessel_knowledge/minecraft/any/``). With the network off, or
   ``VESSEL_KNOWLEDGE_LIVE_FETCH`` off, she gets what is cached and nothing breaks. In her idle and
   will beats the "Game knowledge" block still appears when pages are cached, and a goal she sets
   is still expanded into sub-steps by consulting. The notes cached by the old Minecraft client
   (``plugins/rift_vessel/minecraft/wiki/cache``, gone with the move) are not read any more: they are fetched again.

Publication
-----------

#. Run the release pipeline on GitHub in the official plugins repository: ``latest-develop``
   gets one zip per extension and a signed ``synth-repo.json``; install from it on a clean
   machine. Check that a package contains no ``tests/`` folder (tests live inside each
   extension and are not shipped) and that ``gemini_live`` and ``discord`` are published but
   not installed by default.
#. **mod.io only from main**: when the plugins repositories are merged from ``develop`` to
   ``main``, set the repository VARIABLE ``MODIO_PUBLISH_DEVELOP`` to ``false`` (Settings >
   Secrets and variables > Actions > Variables) in the official plugins repository. The publish
   workflow has the switch (it is on while the variable is unset, so nothing changed before the
   merge); after it only the ``main`` release is published on mod.io and a ``latest-develop``
   build never is. Check the run's "Publish on mod.io" step is skipped on a develop push.
#. The pipeline's test step runs ``ext_tests/`` **and** ``extensions/`` (each extension's own
   ``tests/``): a failing test in either stops the release.

#. **The Rift Vessel needs Goals**: in Plugins, switch Goals off (it is refused while the Vessel
   is on, and the message names it), switch the Vessel off, then try to switch the Vessel on:
   an in-app dialog says Goals is required and offers to switch both on. Decline: nothing
   changes. Restart with Goals off and the Vessel on in the settings: the Vessel stays off.
#. **API calls split (one call, one operation)**: with the plugins repository's current
   builds installed, check that nothing of the old shape is left: (a) Telegram, bot and
   userbot: reply to someone's photo with a question; she describes the photo (the media
   now travels in ``reply_to``); (b) the Telegram userbot after a pause: the messages that
   arrived meanwhile are in the chat history and she does **not** answer them
   (``interfaces.backlog``); (c) the OpenAI API extension: a ``/v1/chat/completions`` call
   answers with her text (``interfaces.request``); (d) a Telegram or Discord call: the
   answering tone still plays when the call is picked up; (e) a fresh install with no
   model still gets the Zen endpoint, and one where you already added an endpoint does not
   (``endpoints.has_cortex``).

Decisions still open (not tests)
--------------------------------

#. The legacy ``engines/external_engines/*`` and the in-tree Gemini Live manager are **deleted**
   (:doc:`removed_code`). Check one real turn through the endpoint of each provider you use
   (OpenRouter, Gemini, Anthropic, xAI, an OpenAI-style one), named like the old engine after
   the start-up migration, and a Gemini Live call through the extension.
#. The OpenAI-compatible, Gemini, Anthropic and ``custom`` endpoint protocols stay in the
   Core on purpose; the prompt and tool renderers and the cortex bridge are built around
   them.
#. Known flaky tests on this machine, unrelated to the platform work: the Telegram userbot's
   process tests (``extensions/telegram/tests/test_extension_telegram_user.py``, a different
   test fails in about half of the runs, also in the layout before the tests moved). A real race is
   possible in the userbot's start-up: worth a look when you test Telegram by hand.
#. Not built: the renderer-agnostic Karada with the VRM renderer as an extension (``official/vrm_renderer``,
   a chat-page slot, and the RetroXR dependency on it). Skin choice stays in the Core; the 3D view and
   the model loading are what moves. It needs a browser session to build and check.
