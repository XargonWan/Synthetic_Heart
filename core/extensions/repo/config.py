"""Which repositories are configured, and what is installed from them.

Two small JSON files under the runtime root, written atomically and readable only by the
Core's user. Neither holds a secret an extension could use: a repository token (for a
private repository) lives in ``repositories.json`` with mode 0600 and is read only by
the transport.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.extensions.manifest import EXTENSION_ID_RE

#: The components the settings migration knew when it kept a single "done" flag.
_MIGRATED_BEFORE_THE_LIST = (
    "official/telegram_bot",
    "official/telegram",
    "official/fluxer",
    "official/matrix",
    "official/radio_host",
    "official/vox_kitten",
    "official/auris_vosk",
    "official/openai_api",
)
#: What the image's own repository was called (see ``builtin_repositories``).
_BAKED_IN_NAME = "bundled"
_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,39}$")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


#: ``modio`` is the Synthetic Heart game on mod.io: it needs no address (see ``repo.modio``).
REPOSITORY_KINDS = ("local", "http", "git", "github", "modio")


class ConfigError(ValueError):
    """A repository or state change that is not acceptable."""


@dataclass
class Repository:
    name: str
    location: str
    kind: str = (
        "local"  # local | http | git | github (release assets; ``branch`` is the tag) | modio
    )
    priority: int = 100  # lower wins when two repositories offer the same version
    enabled: bool = True
    #: The publisher's Ed25519 public key (base64), pinned when the repository is added.
    public_key: str = ""
    #: Refuse an index that is not signed with ``public_key``.
    require_signature: bool = True
    #: Installing from a repository that is not trusted needs an explicit confirmation.
    trusted: bool = False
    branch: str = ""
    token: str = ""
    #: The official repository: always there, cannot be removed or edited, and never stored.
    builtin: bool = False


class RepoStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[Repository]:
        """The official repository, then the ones the operator added."""
        return sorted(
            [*builtin_repositories(), *self._stored()],
            key=lambda r: (r.priority, r.name),
        )

    def _stored(self) -> list[Repository]:
        raw = _read_json(self.path)
        found: list[Repository] = []
        for item in raw.get("repositories", []) if isinstance(raw, dict) else []:
            if isinstance(item, dict):
                try:
                    repo = Repository(**item)
                except TypeError:
                    continue
                if repo.name != OFFICIAL_NAME:  # a stale copy of the built-in one
                    found.append(repo)
        return found

    def save(self, repos: list[Repository]) -> None:
        _write_json(
            self.path,
            {"repositories": [asdict(r) for r in repos if not r.builtin]},
        )

    def add(self, repo: Repository) -> None:
        if not _NAME.match(repo.name):
            raise ConfigError(
                "a repository name is lowercase letters, digits, '_', '-' or '.'"
            )
        if repo.kind not in REPOSITORY_KINDS:
            raise ConfigError(f"kind must be {', '.join(REPOSITORY_KINDS[:-1])} or {REPOSITORY_KINDS[-1]}")
        repos = self.load()
        if any(r.name == repo.name for r in repos):
            raise ConfigError(f"a repository named {repo.name!r} already exists")
        repos.append(repo)
        self.save(repos)

    def remove(self, name: str) -> bool:
        if name == OFFICIAL_NAME:
            raise ConfigError(
                "the official repository is built in and cannot be removed"
            )
        repos = self.load()
        kept = [r for r in repos if r.name != name]
        if len(kept) == len(repos):
            return False
        self.save(kept)
        return True

    def get(self, name: str) -> Repository | None:
        return next((r for r in self.load() if r.name == name), None)

    def update(self, name: str, **changes: Any) -> Repository:
        if name == OFFICIAL_NAME:
            raise ConfigError(
                "the official repository is built in and cannot be edited"
            )
        repos = self.load()
        for repo in repos:
            if repo.name == name:
                for key, value in changes.items():
                    if not hasattr(repo, key):
                        raise ConfigError(f"unknown repository setting {key!r}")
                    setattr(repo, key, value)
                self.save(repos)
                return repo
        raise ConfigError(f"no repository named {name!r}")


@dataclass
class InstalledRecord:
    version: str
    sha256: str
    repo: str = ""
    installed_at: float = 0.0
    enabled: bool = True
    default_install: bool = False
    #: The version kept for rollback, if any.
    previous_version: str = ""
    previous_sha256: str = ""


#: The official extension repository, pinned: its address and its publisher's key.
OFFICIAL_NAME = "official"
OFFICIAL_REPO = "XargonWan/synthetic-heart-official-plugins"
#: The rolling release the catalog and the packages are published to: ``latest`` for the
#: ``main`` branch, ``latest-develop`` for ``develop`` (until main is released, develop).
OFFICIAL_CHANNEL = "latest-develop"
OFFICIAL_KEY = "cRgFJxeqnbfGN+CPSeXhINTQr7z7SxNCdYtzrNObXGY="


def official_repository() -> Repository:
    """The official repository: trusted, signed with the pinned key, built in.

    ``SYNTH_OFFICIAL_CHANNEL`` picks another rolling release (``latest`` for the ``main``
    channel); the key and the address stay pinned."""
    return Repository(
        name=OFFICIAL_NAME,
        location=OFFICIAL_REPO,
        kind="github",
        branch=os.environ.get("SYNTH_OFFICIAL_CHANNEL", "").strip() or OFFICIAL_CHANNEL,
        public_key=OFFICIAL_KEY,
        require_signature=True,
        trusted=True,
        builtin=True,
    )


def modio_repository(name: str = "modio") -> Repository:
    """The Synthetic Heart game on mod.io, as a repository the operator adds with one click.

    There is nothing to type: the game is one, and everybody publishes to it. It is never
    trusted and carries no key (mod.io signs nothing), so each install is confirmed."""
    return Repository(
        name=name or "modio",
        location="mod.io",
        kind="modio",
        require_signature=False,
        trusted=False,
    )


def builtin_repositories() -> list[Repository]:
    """The repositories that are always there. A function, so tests can stand in for the
    network (they never reach GitHub).

    The image used to bake the default extensions in (``scripts/build_bundled_extensions.py``,
    a local ``bundled`` repository). Removed in commit 805c5d53; find the files with
    ``git log --diff-filter=D -- scripts/build_bundled_extensions.py``."""
    return [official_repository()]


#: Scarlet-Raine's repository: **not** official, but put in the list at the first start (and
#: removable like any other). It carries the Stage and the Dashboard, which are hers. The
#: address follows the repository if it is transferred (GitHub redirects).
RAINE_NAME = "scarlet-raine"
RAINE_REPO = "XargonWan/synthetic-heart-raine-plugins"
RAINE_KEY = "D8ZvN64cgtEy8jR0wjyiTJG5nMjxjA92b9LqScPvYWc="

#: Extensions that changed publisher when they moved to another repository: the installed
#: copy, its data and its grants follow (``Installer.migrate_renamed``).
RENAMED_EXTENSIONS = {
    "official/synth_stage": "scarlet-raine/synth_stage",
    "official/synth_dashboard": "scarlet-raine/synth_dashboard",
}


def raine_repository() -> Repository:
    """Scarlet-Raine's repository: signed with its own pinned key, trusted (what it offers
    as a default installs on a first start), stored like one the operator added."""
    return Repository(
        name=RAINE_NAME,
        location=RAINE_REPO,
        kind="github",
        branch=os.environ.get("SYNTH_RAINE_CHANNEL", "").strip() or OFFICIAL_CHANNEL,
        public_key=RAINE_KEY,
        require_signature=True,
        trusted=True,
    )


def provisioned_repositories() -> list[Repository]:
    """Repositories added at the first start. A function, like ``builtin_repositories``, so
    tests do not reach the network."""
    return [raine_repository()]


@dataclass
class State:
    extensions: dict[str, InstalledRecord] = field(default_factory=dict)
    #: Whether the first-start defaults were handled, and which ones were uninstalled
    #: on purpose (they are not put back).
    defaults_done: bool = False
    declined: list[str] = field(default_factory=list)
    #: The extensions whose old in-tree settings were carried over
    #: (``core.extensions.legacy``): each runs once, so a component added later still
    #: gets its turn on an installation that migrated the others long ago.
    legacy_migrated: list[str] = field(default_factory=list)
    #: Repositories added by the Core itself at the first start (``provisioned_repositories``):
    #: each once, so one the operator removed is not put back.
    seeded_repos: list[str] = field(default_factory=list)


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> State:
        raw = _read_json(self.path)
        state = State()
        if not isinstance(raw, dict):
            return state
        for ext_id, record in (raw.get("extensions") or {}).items():
            if isinstance(record, dict) and EXTENSION_ID_RE.match(str(ext_id)):
                try:
                    installed = InstalledRecord(**record)
                except TypeError:
                    continue
                if installed.repo == _BAKED_IN_NAME:
                    # Installed from the repository the image used to carry: the same
                    # extensions come from the official repository now.
                    installed.repo = OFFICIAL_NAME
                state.extensions[ext_id] = installed
        state.defaults_done = bool(raw.get("defaults_done"))
        migrated = raw.get("legacy_migrated")
        if isinstance(migrated, list):
            state.legacy_migrated = [m for m in migrated if isinstance(m, str)]
        elif raw.get("legacy_done"):
            # Written before the list existed: these were the components then.
            state.legacy_migrated = list(_MIGRATED_BEFORE_THE_LIST)
        state.declined = [d for d in raw.get("declined", []) if isinstance(d, str)]
        state.seeded_repos = [
            r for r in raw.get("seeded_repos", []) if isinstance(r, str)
        ]
        return state

    def save(self, state: State) -> None:
        _write_json(
            self.path,
            {
                "extensions": {
                    k: asdict(v) for k, v in sorted(state.extensions.items())
                },
                "defaults_done": state.defaults_done,
                "legacy_migrated": sorted(set(state.legacy_migrated)),
                "declined": sorted(set(state.declined)),
                "seeded_repos": sorted(set(state.seeded_repos)),
            },
        )

    def is_enabled(self, extension_id: str) -> bool:
        """Extensions not recorded here (a development folder) are on."""
        record = self.load().extensions.get(extension_id)
        return True if record is None else record.enabled


def now() -> float:
    return time.time()
