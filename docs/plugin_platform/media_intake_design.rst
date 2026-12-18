How the Core hands a file to the plugin that can read it
=========================================================

.. warning::

   **This is a draft, not code.** It was written after reading ``core/media_dispatcher.py``,
   ``core/extensions/manifest.py``, ``core/extensions/recon.py``, ``core/extensions/actions.py``,
   ``core/agent_tool_executor.py`` and the attachment path of ``core/plugin_instance.py``. Names
   and limits below are proposals. Nothing here is promised to stay: when a better road shows up,
   this page and the code change together, with no compatibility layer.

The problem
-----------

A person sends a long document. No engine takes it as input, so the Core saves it in the sandbox
and tells the model where it is (``core/attachment_notice.py``). Reading it then depends on the
model **choosing** to call the action of the document extension, and that action is
*agent-scoped* (it declares ``external_effects``, so the chat catalog does not carry it). The
result, seen live: a whole agent loop runs on a web model just to read a file, and it fails often.

For images and audio the Core does not ask the model anything: ``core/media_dispatcher.py`` gives
the file to Iris or Auris before the turn. Documents have no such step, because the reader is an
**extension** and the Core must not name one (it may be absent).

Three levels, by who decides that the action is needed
------------------------------------------------------

1. **The Core decides (intake).** A file arrives that no engine takes, and a connected extension
   declared "I turn this MIME type into text". The Core calls that action before the turn and
   puts the answer into the turn, as it does with an Iris description. Structural: the MIME type
   and the manifest, never the words of the message. *Documents, spreadsheets, archives.*
2. **The model decides, in chat (capability).** The action declares a ``scope`` that the chat
   catalog carries. The model decides *whether* from what the person asks. *Mixing two songs:*
   it needs the intent, not a file type; one or two calls are enough. Nothing new is needed here
   beyond typed, described fields (see "Already done" below).
3. **The model decides, with a loop (agent).** Several dependent steps, or no extension for it.

Each level falls through to the next: no extension that handles the MIME type → the note with the
path (today) → the agent. A missing or disabled extension changes nothing else.

What an extension declares
--------------------------

A new table in the manifest, next to ``[[provides.recon]]``::

    [[provides.intake]]
    action     = "document_extract_text"   # one of provides.actions
    mime       = ["application/vnd.oasis.opendocument.*", "application/epub+zip",
                  "application/rtf", "text/*"]      # exact types or "type/*", "…subtype.*"
    file_field = "path"                    # the action's ``file`` field that gets the path
    text_key   = "content"                 # key of ``data`` that holds the text
    more_key   = "next_offset"             # optional: key of ``data``: where to go on
    more_arg   = "offset"                  # optional: the argument that takes it

Rules, in the style of the existing parsers (``_parse_recon``, ``_parse_protocols``):

* at most 4 entries per extension; ``mime`` entries match a small regex; unknown keys are an error;
* ``action`` must be in ``provides.actions`` and, when the extension registers its action specs,
  ``file_field`` must be a field of type ``file`` of that action (refused otherwise);
* the declaration does nothing until the operator grants a new capability, ``media.intake``
  (declared in ``permissions.capabilities`` like every other). Installing grants nothing.

What the Core does
------------------

A new module, ``core/media_intake.py``, small and import-safe:

* a registry ``{extension_id: [IntakeProvision]}`` filled when an extension session connects and
  emptied when it stops (the same lifecycle as the recon object in ``core/extensions/recon.py``).
  The Core imports nothing from the extension;
* ``find(mime_type)`` → the provision that matches, exact type before pattern, or ``None``;
* ``async run(item, provision)``: calls ``agent_tool_executor.execute(action, {file_field: path})``,
  so the **same safety gate** applies as to any tool, with a short timeout. Any failure, a
  timeout, an ``error`` status or an empty text → ``None``, and the turn takes the old road.

Where it hooks in: ``core/plugin_instance.py::_announce_unopened_attachments``. Today it stages
each file the engines cannot take and writes the "received and saved at <path>" note. With intake:

1. for each staged file, ask ``media_intake.find(mime)``; if there is a provision, run it;
2. on success, the turn gets a block in place of the plain note, the same way the Iris block is
   added: the file name, its type and size, the text (cut at ``MEDIA_INTAKE_MAX_CHARS``), and, when
   ``more_key`` says there is more, that the text is the first part and which action and argument
   carry on (names taken from the manifest, never written in the Core);
3. on failure, the note as it is today, and the turn is still routed to the agent as it is now.

Whether to also set ``agent_needed`` when there is more text is **not** decided here: with the
first part and "there is more" in front of it, the Recon step can judge "read it all" as agentic,
and a plain "what is it about?" can be answered from the first part. To be measured, not assumed.

Configuration: ``MEDIA_INTAKE_ENABLED`` (default on), ``MEDIA_INTAKE_MAX_CHARS`` (the part put into
the turn), ``MEDIA_INTAKE_TIMEOUT_SEC``.

What changes in the document extension
--------------------------------------

Only its manifest: one ``[[provides.intake]]`` table (above) and ``media.intake`` in its
capabilities. The action and its answer (``data.content``, ``data.next_offset``, parts left) already
exist. Its own limit stays as it is (120 MB for one archive member).

Open questions
--------------

* **What the engine can take.** ``is_supported_type`` is a fixed list of MIME types. An engine
  that takes no attachments at all (a web model such as Zen) still gets a PDF "inline" and drops
  it. The intake should run on what **the active engine** cannot take, not on a static list. Not
  checked yet.
* **History.** The text block is part of the message text and is saved in the chat history. A
  6000-character part per document would weigh on every later turn. Options: keep a short marker
  in the history and the text only in the turn; or store the part under the media's message id, as
  Iris does for a description.
* **Privacy.** The text comes from a file sent in one chat. It stays in that turn and that chat's
  history, like an Iris description; no new path out of the chat is created.
* **A second user.** The rule of two applies: documents are the only user today. The declaration is
  written neutrally (types, one action, two keys) so that a spreadsheet or archive reader can reuse
  it unchanged.

Already done on the way
-----------------------

* The tool registry no longer types every field of an extension action as ``string``: the schema
  keeps each field's type and description (an integer was offered as ``"4000"``).
* A file given to an action as input is bounded by the media storage quota, not by the 25 MB cap
  of a chat attachment, so a long document reaches the reader whole and is read in parts.

Plan
----

1. ``[[provides.intake]]`` in ``core/extensions/manifest.py`` with its parser and tests.
2. ``core/media_intake.py`` and its registration with the extension session; tests with a stand-in
   extension (as in ``tests/test_extensions_*.py``), never the official one.
3. The hook in ``_announce_unopened_attachments``, the three settings, the history decision.
4. The manifest of ``document_skill``, then a live check with a large ODT.

See also :doc:`document_study_design` (reading a long book part by part) and
:doc:`extension_runtime`.
