Extensions and mod.io
=====================

Synthetic Heart is **fully pluggable**: the Core stays small (the message chain,
Cortex, memory, GRILLO, SOUL, the Karada State Server, the calendar and the
WebUI) and everything else is an **extension** you install, update and remove
from the WebUI. Interfaces (Telegram, Discord, Matrix, ...), every engine (LLM,
Vox, Auris, Iris, Live), the VRM renderer, game adapters (Minecraft, RetroXR),
the Dashboard and the radio DJ are all extensions.

.. contents::
   :local:
   :depth: 2

What an extension is
--------------------

* **One file.** An extension is a single package (an uncompressed zip) with a
  ``synth-extension.toml`` manifest inside: its identity (``official/radio_host``),
  version, what it provides, what it needs and what it may do.
* **Its own process.** Every extension, the official ones included, runs in a
  separate process and talks to the Core only through the public, versioned,
  permission-checked API. It cannot import ``core.*`` and never gets the
  database or the Core's secrets. A crash in an extension does not touch the
  Core.
* **Installed and on/off are independent.** *Off* keeps the files and stops the
  process; *uninstalled* removes the files. Some official extensions are
  installed on the first start (``default_install``) and can be uninstalled.

For the developer side see :doc:`plugin_platform/extension_developer_guide`;
for the runtime and the API see :doc:`plugin_platform/extension_runtime`.

Where extensions come from
--------------------------

Extensions are fetched from **repositories**. Open **Plugins** in the WebUI: the
catalog and the repository list are read again every time you open the tab (at
most once a minute), and the 🔄 button reads them on demand.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Repository
     - What it is
   * - **Official**
     - ``XargonWan/synthetic-heart-official-plugins``, built in. Signed: the
       catalog carries an Ed25519 signature the Core checks. It is the only
       repository whose extensions may be installed by default.
   * - **mod.io**
     - The community's repository, the Synthetic Heart game on mod.io
       (https://mod.io/g/synthetic-heart). Added with one click
       (**Plugins > Repositories > Add mod.io**), no address to type. Anybody
       can publish an extension there. Never signed and never trusted by
       default: every install asks for your confirmation and the official
       ``official/...`` names are never taken from it. See
       :doc:`plugin_platform/repository_implementation`.
   * - **Others**
     - Any Git or GitHub repository, an HTTP address or a local folder, added
       from the same page (or ``python -m core.extensions.cli repo add``).

Compatibility
-------------

Every extension states the Core API it was written for (``compat.core_api``, a
version range, for example ``>=0.1,<1``) and, when it ships native code, the
platform it was built for. Both are checked **before** anything is installed,
from the catalog entry, and again when the Core resolves what can start:

* an extension that needs a Core API this Core does not provide, or that was
  built for another platform, is refused with the reason and nothing changes on
  disk;
* a missing or incompatible **required** dependency excludes the extension (and
  whatever requires it) with the reason; optional dependencies never block an
  install;
* two extensions that claim the same interface or action are both held back and
  you choose which one to keep;
* the exclusion is always per extension: a broken or incompatible one never
  stops the Core or its neighbours.

An update only comes from the repository the extension was installed from, so a
newer copy elsewhere is never taken for an update.

Publishing your own
-------------------

Write the extension with the SDK, build the package and publish it to mod.io
(or to a repository of your own). The official repository's
``scripts/publish_modio.py`` shows the exact steps and the metadata mod.io needs
(id, version, SHA-256, ``core_api``, platform, capabilities). The extension's
``[[changelog]]`` becomes the changelog of the file on mod.io.
