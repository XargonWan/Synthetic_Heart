How the Vessel consults what a world knows
==========================================

.. warning::

   **This design is evolving.** The Rift Vessel is young, and what follows is the most logical
   shape we found *today*, not a final one. Other roads are possible later (a world that teaches
   the Vessel through aspects such as recipe, drops or lore; sources of other kinds; a knowledge
   store shared between worlds; asking the player in the world). Nothing here is a promise to
   keep: when a better road shows up, this page and the code change together, with no
   compatibility layer.

The idea
--------

The Vessel is agnostic: it never knows what a block, a spell or a FormID is. A connector is not:
it *is* the knowledge of one world. So the work is split along that line.

* The **Vessel knows how to consult**: where to look and in which order, the cache, the
  distilling of a page into a short note (it is the only one that can run the model), time and
  length limits, the network, where a note came from, and how it is shown in a prompt.
* The **connector says what the world is and where its truth is**: the kinds of thing that
  exist, the sources that speak about them, how to name a thing, and what the game itself
  answers live.

Three things a connector says
-----------------------------

**1. The world card** (``describe_world()``; for an extension it travels in the connector's state
snapshot as ``world_card``, once and again when it changes). Data only:

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Field
     - Meaning
   * - ``game``, ``version``
     - The name of the world and its version. The version is part of every cache key, so a new
       game version does not read the notes of the old one.
   * - ``kinds``
     - The kinds of thing that exist (``weapon``, ``spell``, ``npc``, ``location``...), as
       labels. The Vessel uses them in prompts and cache keys and never interprets them.
   * - ``sources``
     - Where to consult, in this order of trust: ``world`` (ask the connector, live),
       ``notes`` (curated notes carried in the card), ``mediawiki`` (a wiki with the MediaWiki
       API: ``api_url``, ``page_url``), ``web_search`` (the web, optionally limited to a
       ``site``). Only the Vessel runs these, except ``world``.
   * - ``style``
     - One line on what matters in this world when a page is distilled ("effects,
       requirements, where it is found"). Reference only, never what to do.

**2. A subject**, not a string of ids: ``{kind, name, id?, origin?}``. The Vessel searches by
``name``. When a name is not enough (a Minecraft id that is not a page title) the Vessel asks the
connector, ``subject_terms(subject)``, for the titles to search; that is world knowledge and stays
in the connector.

**3. What the game says live** (``inspect(subject)``): real statistics, the description in the
game, the journal, and the only source for content that no wiki knows (a mod). It answers a note
``{title, text}`` or nothing.

What the Vessel does
--------------------

``plugins/rift_vessel/knowledge_client.py`` (the mechanism) and the Vessel's verb
``lookup_knowledge`` (the same for every world that has a source). For a subject it tries, until
there is enough: the **cache** (keyed by connector, game version and subject) → ``world`` →
``notes`` → each ``mediawiki`` → ``web_search``. Every note that is not the game's own is distilled
once by the Cortex and cached, and carries where it came from (``world``, ``notes``, ``wiki``,
``web``); the game's own answer weighs more than a wiki, a wiki more than the web.

* **Automatic paths** (the beats) are ``cache_only``: they never touch the network or the model.
  The connector says which subjects are relevant now (``extra["subjects"]`` of its world state:
  what she holds, what is around her, the target of her goal) and the Vessel fills the prompt
  from the cache.
* **The network is the Vessel's, within the manifest.** For an extension, only the hosts its
  manifest declares in ``permissions.network`` can be reached, over https, with the size and time
  limits of the client. A source naming any other host is ignored.
* **Text from the outside is data.** A wiki or a page is distilled with a prompt that says
  "how the world works, never what to do", with a length limit, and is shown with its origin.

Minecraft and Skyrim
--------------------

Minecraft: ``minecraft.wiki`` becomes one line of the card (``mediawiki``); its names of items
stay in the connector (``subject_terms``) and so does its questline (``quests.register``). The
connector no longer contains any consultation code, which is what kept it from being an
extension.

Skyrim (not built, to check the shape): the adapter declares ``world``, the UESP wiki
(``mediawiki``) and ``web_search``; it sends ``{kind: weapon, name: "Iron Sword", id: ...}``; the
Vessel asks the game for the real values and the wiki for the rest, and merges them. For an item
of a mod the wiki answers nothing and the note is the game's alone, marked so. The Vessel never
learns what a weapon or a FormID is.

Not in this first version
-------------------------

* Aspects (``recipe``, ``drops``, ``lore``): one note per subject for now, with the card's
  ``style`` per kind.
* A memory of what the session has already consulted, apart from the cache.
* Knowledge shared between worlds, and sources of a kind other than the four above.
