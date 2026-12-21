Studying a document too long to read in one go
==============================================

.. warning::

   **This design is evolving, and none of it is built.** What exists today is only the first
   step (reading a long text in parts, below). The rest is the shape we think is right *now*,
   written down so it is decided on facts and not rebuilt from memory. Nothing here is a
   promise: when a better road shows up, this page and the code change together.

The problem
-----------

A person sends a novel. A model with a limited context cannot hold it, and one reading of the
whole text is out of reach for a web engine: a turn on the shared engine takes about 45 seconds
(measured on a live turn), and the engine drops under load, so readers cannot be run in
parallel. A Drone (single level, ``DRONE_MAX_ITERATIONS`` 3, ``DRONE_TURN_TIMEOUT_SEC`` 90)
reads two or three parts per spawn and forgets everything but the concise result it returns.

No amount of chunking makes the model *hold* the book. The honest goal is the one a reader has:
notes per chapter, a summary of the whole, and the book open on the desk to go back to the
passage under discussion.

Step 1, built: a long text comes in parts
-----------------------------------------

``document_extract_text`` (``document_skill``) returns one part at a time (12000 characters by
default; ``max_chars`` up to 55000 for a model that can take more) and says where it stands:
``offset``, ``next_offset`` (``None`` at the end), ``total_chars``, ``total_parts`` and
``parts_left``. The model passes ``next_offset`` as ``offset`` to go on, so it knows how long the
rest will take and can tell the person before it starts and as it goes. The text of the last
document read is kept for the next call (the Core hands every call a fresh copy of the file, so
the cache is keyed by what the file is, not by its name), so reading a long book part by part
does not read the whole file again for every part. Parts are cut at a paragraph, line or
sentence end when one is near the end of the part.

Step 2, not built: layered notes
--------------------------------

1. **Map.** ``document_list_sections`` splits the work into chapters. One section at a time (a
   Drone's budget fits that) is summarised: what happens, who is in it, the facts that matter.
2. **Long memory.** Each summary is filed in SOUL with ``SoulService.ingest_summary`` under a
   stable ``source_key`` (the document and the section), so running it twice updates one cell. A
   summary of the whole work is filed too.
3. **On demand.** When the person talks about a passage, the synth recalls the notes
   (``SoulService.recall`` limited to that source) and reopens the original text of the section
   with the cursor.
4. **Provenance.** The cells say they are summaries made from the text, so the synth can tell
   "I read chapter 7 closely" from "I know the others from my notes", and never claims a
   reading it did not do.

What has to exist first
-----------------------

* **Kind.** ``INGEST_KINDS`` in ``core/soul/service.py`` has no kind for a document, so one is
  added.
* **Privacy: deliberately left for later.** ``ingest_summary`` has no audience: its cells are
  ``shared`` (see the ``TODO(privacy)`` in the same file), so a document sent in a private chat
  would be recallable in other chats (``MemCell.visibility`` is what a one-to-one chat uses to stay
  private). The maintainer decided this does not matter for now and that privacy will be worked on
  as a whole later; until then notes of a document are shared. Nothing here depends on it, and it
  must not be forgotten when that work starts.
* Who runs the loop. An extension cannot write to SOUL (a new gateway API would have to follow
  the rules of ``api_inventory.rst``: one call, one operation, the Core fixes the scope), and a
  Drone cannot be the coordinator (single level, bounded). So either a small Core service walks
  the chapters, or a bounded job is added to the extension platform. A background job on the
  shared engine must also stay below people in priority (as ``turns.request`` does).
* **Prove it helps before building it.** Run the experiment first, on a real book: summaries
  per chapter, then questions about the whole work answered with and without them, judged
  against the text. ``scripts/compaction_gate.py`` did this for the diary; the same shape fits
  here. A representation that does not improve the answers is not worth its cost.

Open questions
--------------

* Chunk size from the engine's own budget instead of a fixed 12000 (the ``downstream_char_budget``
  of an endpoint is off by default).
* Whether the notes expire with the file (the media storage deletes old files; the notes would
  outlive them) or are kept as ordinary memories.
* What the person sees while it runs: progress in the chat, and a way to stop.
