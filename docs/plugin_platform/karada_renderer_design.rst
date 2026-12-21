Karada without VRM: design and the decisions it needs
=====================================================

Status as of 2026-12-08: **steps 1 to 3 are done**: the payloads are renamed (below), the chat page
has a renderer slot (:doc:`extension_runtime`, "The avatar renderer slot") and the VRM viewer is the
extension ``official/vrm_renderer`` (a default install; RetroXR requires it). What is left is a run
in a real browser against the real Core page (the manual checklist); the older template
``synth_webui_index.html``, which was not served, is gone (:doc:`removed_code`). The decisions were taken: the neutral prefix is
``avatar_*`` (Karada is a bigger concept than the model format), the 3D view and the loading of the
model go to the VRM renderer extension, the choice of the skin (files, the Persona tab) stays in the
Core, and the chat page gets a fixed slot the renderer fills.

What is VRM-shaped today
------------------------

Karada (``core/animation_handler.py``, ``core/karada_transport.py``, ``core/karada_api.py``) is
the single source of truth for what the avatar does. Its state is logical (an animation state,
a face, an expression, audio, a presence), but the **wire payloads** carry VRM in their names:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Payload ``type``
     - What it says
   * - ``vrm_animation_v2``
     - Play the animation state ``state`` (``think``, ``write``, ``idle``...), with the clip
       descriptor of the skin.
   * - ``vrm_face``
     - Blend-shape weights (``values``) for the mouth and the face.
   * - ``vrm_expression_set`` / ``vrm_expression_clear``
     - Hold or drop an expression (``targets``).
   * - ``vrm_presence``
     - ``summon`` while she is being introduced into a world, ``idle`` otherwise.
   * - ``vrm_model``
     - Which model to load: ``name``, ``url`` (and the loaded model's hash).
   * - ``vrm_preload``
     - Fetch an animation clip before it is needed.

Who reads them: the classic WebUI and its chat page (``core/webui_templates``,
``res/synth_webui/js``: three.js and the VRM loader are Core static files), the Karada API
(``/api/karada``, REST and WebSocket), every extension that is a Karada transport
(``karada.frame``: RetroXR forwards them to the mod, which has its own puppet and face code,
``scripts/karada_puppet.gd`` and ``scripts/vrm_face.gd``), and the skins (``skins/*/persona.json``
maps blend shapes). ``core/webui.py`` alone has 109 mentions of ``vrm_*`` (model upload,
the model list, the active model), ``core/animation_handler.py`` 49.

Which way a served model faces
------------------------------

A VRM 0.x model faces -Z and a VRM 1.0 one faces +Z. A client that loads the file as it is (the
RetroXR mod reads it with Godot's own glTF importer) cannot tell which it got, and the mod expects
-Z: a VRM 1.0 skin (``Rekku_christmas``, ``Zero``) came out of the teleporter with its back to the
room and walked backwards. So **every model Karada serves faces -Z**: ``core/vrm_front.py`` turns a
VRM 1.0 file half a circle about the vertical axis on the way out (``/avatars`` and ``/skins``; the
asset manifest hashes what is served), marks it ``asset.extras.synthFront`` so it is not turned twice,
and leaves the file on disk as it was authored. A VRM 0.x file is served untouched. A renderer that
needs to know measures it (the left arm is on -X when the model faces -Z); the VRM renderer extension
does, instead of reading the VRM version.

What is already independent of the format: the state names (``think``, ``write``...), the
audio frame (URL, lip-sync, text), and Karada's own logic (presence, the expression timeline).

Done: the rename (2026-12-07)
-----------------------------

``vrm_animation_v2`` is now ``avatar_animation``, ``vrm_face`` ``avatar_face``,
``vrm_expression_set`` / ``vrm_expression_clear`` ``avatar_expression_set`` /
``avatar_expression_clear``, ``vrm_presence`` ``avatar_presence``, ``vrm_preload``
``avatar_preload`` and ``vrm_model`` ``avatar_model`` (also the key of ``/api/karada/state``), which
now carries ``format`` (``"vrm"``: ``core.animation_handler.MODEL_FORMAT``). It changed in the Core, the
classic WebUI's socket handler, the Karada API, the RetroXR extension and the RetroXR mod in one step,
with no compatibility names: an older mod does not understand ``avatar_expression_clear`` (it
ignores it) and must be updated.

Proposal
--------

#. **Rename the payloads once** (done, see above), in the Core, the WebUI, the Karada API and the mod, with no
   compatibility names (the platform keeps none): ``vrm_animation_v2`` to ``avatar_animation``,
   ``vrm_face`` to ``avatar_face``, ``vrm_expression_set/clear`` to ``avatar_expression_set/clear``,
   ``vrm_presence`` to ``avatar_presence``, ``vrm_model`` to ``avatar_model`` (with ``format``:
   ``"vrm"``), ``vrm_preload`` to ``avatar_preload``. It is data-free: Karada's state lives in
   memory and in the skin folders, nothing stored carries the names. The RetroXR mod and the
   Karada API clients change in the same step (the mod is rebuilt and installed as for any
   change), so one release is incompatible with the previous mod.
#. **A renderer is an extension** (``official/vrm_renderer``, a default install): it ships the
   three.js and VRM loader files and the chat page's 3D view, and is the only thing that knows
   VRM. The Core serves the skins and the Karada state as before and keeps the state server
   running when no renderer is installed.
#. **A UI slot for the renderer**: the chat page needs a fixed place (the stage behind or
   beside the chat) that an extension fills, as the Activity, Logs and "More..." slots exist
   for windows. With no extension in it the chat page shows no 3D environment.
#. **Dependencies**: RetroXR declares ``requires.extensions`` on the renderer only if the
   renderer is what serves the model files; today the mod fetches them from ``/skins`` itself,
   so it does not need it (see the first question).

Decisions needed
----------------

.. list-table::
   :header-rows: 1
   :widths: 5 55 40

   * - #
     - Question
     - Why it matters
   * - 1
     - **Answered:** RetroXR is taken to depend on the VRM renderer (there is only VRM today;
       Inochi2D and Live2D are planned as other renderers). It declares
       ``[[requires.extensions]] id = "official/vrm_renderer"`` when that extension exists.
     - The code needs only ``/skins`` and ``/api/karada/assets/manifest``: the dependency is a
       statement about the renderer, not something the connector checks.
   * - 2
     - **Answered:** the neutral names are ``avatar_*``.
     - Done.
   * - 3
     - **Answered:** a one-step rename is acceptable.
     - Done.
   * - 4
     - **Answered:** the skin selection stays in the Core; the 3D view and the loading of the
       model move to the extension, which fills a fixed slot of the chat page.
     - **Done (2026-12-08).** The viewer was already a module (``vrm-viewer.mjs`` and four helpers);
       it moved as it was into ``extensions/vrm_renderer/web/`` of the plugins repository (imports
       made relative), the stage slot is ``renderer_slot.js``, and RetroXR declares
       ``[[requires.extensions]] id = "official/vrm_renderer"``. The source-text tests of the viewer
       moved with it (``extensions/vrm_renderer/tests``); three of them (the blink think case, two
       idle-emotion strings) were already failing in the Core and were left out.
