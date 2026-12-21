"""Frameworks an extension runs on (Node.js, ...), fetched by the Core from official sources.

An extension that needs a framework does not ship it and does not download it: it **declares**
it (``[[requires.runtimes]]`` in its manifest) and the Core provides it. That keeps three things
in one place:

* **Where it comes from.** The catalog below is the Core's own list of official builds: the
  address (the project's own download site) and the SHA-256 of each build, reviewed and pinned
  here. A manifest never names an address, so an extension cannot point the Core at a download
  of its choosing, and a build whose hash differs is refused.
* **Once, shared.** ``<root>/runtimes/<name>/<version>/`` holds one copy for every extension
  that needs it. Which extensions use it is not stored anywhere: it is read off the installed
  manifests, so the count cannot drift.
* **Gone when nobody needs it.** Uninstalling the last extension that uses a build removes
  it (:meth:`RuntimeStore.prune`); the frameworks' own packages live inside the extension and
  go with it.

The install shows what it is doing by name ("Downloading node 22.23.5", "Installing the node
packages of Minecraft") through :mod:`core.extensions.repo.progress`.

Node.js packages are installed from the extension's lockfile with ``npm ci --ignore-scripts``:
exactly what was reviewed, with no install script run, and only from the npm registry (a lockfile
that points anywhere else is refused).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from core.extensions.manifest import Manifest, RuntimeRequirement
from core.extensions.repo import progress

#: Marker written when a build is completely unpacked: a half-unpacked folder is never used.
DONE = ".synth-complete"
MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024
REGISTRY_HOSTS = ("https://registry.npmjs.org/",)
NPM_TIMEOUT_SEC = 900


class RuntimeProvisionError(RuntimeError):
    """A framework could not be provided (shown to the person installing)."""


@dataclass(frozen=True)
class Build:
    """One official build: where it is, and the SHA-256 it must have."""

    url: str
    sha256: str
    #: The folder inside the archive that holds the framework.
    top: str


def _node(version: str, arch: str, sha256: str) -> Build:
    name = f"node-v{version}-linux-{arch}"
    return Build(f"https://nodejs.org/dist/v{version}/{name}.tar.xz", sha256, name)


#: name -> version -> platform -> build. Only official sites; hashes from the project's own
#: signed checksum list (nodejs.org ``SHASUMS256.txt``). Add a version here when it is reviewed.
CATALOG: dict[str, dict[str, dict[str, Build]]] = {
    "node": {
        "22.23.5": {
            "linux-x64": _node(
                "22.23.5",
                "x64",
                "cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8",
            ),
            "linux-arm64": _node(
                "22.23.5",
                "arm64",
                "2babb9eb5264860d540849f4b064a6fbdebcdc323657d9d382ce23d313fd5e09",
            ),
        }
    }
}


def platform_key() -> str:
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine, machine
    )
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    return f"{system}-{arch}"


def resolve(
    name: str,
    specifier: str,
    *,
    catalog: dict[str, dict[str, dict[str, Build]]] | None = None,
) -> str:
    """The newest catalogued version of ``name`` that satisfies ``specifier``."""
    versions = (catalog if catalog is not None else CATALOG).get(name)
    if not versions:
        raise RuntimeProvisionError(
            f"the framework {name!r} is not one this SyntH can provide"
        )
    try:
        wanted = SpecifierSet(specifier or "")
    except InvalidSpecifier as exc:
        raise RuntimeProvisionError(f"bad version for {name}: {specifier!r}") from exc
    fitting: list[tuple[Version, str]] = []
    for text in versions:
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if version in wanted:
            fitting.append((version, text))
    if not fitting:
        known = ", ".join(sorted(versions))
        raise RuntimeProvisionError(
            f"no {name} version {specifier or '(any)'} is available (this SyntH knows {known})"
        )
    return max(fitting)[1]


class RuntimeStore:
    """The shared folder of frameworks, and the work of putting them there."""

    def __init__(
        self,
        root: Path,
        *,
        catalog: dict[str, dict[str, dict[str, Build]]] | None = None,
        opener: Callable[[str], object] | None = None,
        platform_name: str | None = None,
    ) -> None:
        self.root = Path(root)
        self._catalog = catalog if catalog is not None else CATALOG
        self._open = opener or self._urlopen
        self._platform = platform_name

    # ----------------------------------------------------------------- layout

    def platform(self) -> str:
        return self._platform or platform_key()

    def directory(self, name: str, version: str) -> Path:
        return self.root / name / version

    def path(self, requirement: RuntimeRequirement) -> Path | None:
        """The unpacked framework that serves ``requirement``, or ``None`` if it is not there."""
        try:
            version = resolve(
                requirement.name, requirement.version, catalog=self._catalog
            )
        except RuntimeProvisionError:
            return None
        found = self.directory(requirement.name, version)
        return found if (found / DONE).is_file() else None

    # --------------------------------------------------------------- providing

    @staticmethod
    def _urlopen(url: str) -> object:
        return urllib.request.urlopen(url, timeout=60)  # noqa: S310 - https, pinned hash

    def fetch(self, requirement: RuntimeRequirement) -> Path:
        """Make sure the framework is here, downloading the official build if it is not."""
        version = resolve(requirement.name, requirement.version, catalog=self._catalog)
        target = self.directory(requirement.name, version)
        if (target / DONE).is_file():
            return target
        builds = self._catalog[requirement.name][version]
        build = builds.get(self.platform())
        if build is None:
            raise RuntimeProvisionError(
                f"there is no official {requirement.name} {version} build for this "
                f"platform ({self.platform()}): install it yourself or use another machine"
            )
        label = f"{requirement.name} {version}"
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=target.parent, prefix=".fetch-"
        ) as scratch:
            archive = Path(scratch) / "build.tar.xz"
            self._download(build, archive, label)
            progress.phase(f"Unpacking {label}")
            with tarfile.open(archive) as bundle:
                bundle.extractall(scratch, filter="data")
            unpacked = Path(scratch) / build.top
            if not unpacked.is_dir():
                raise RuntimeProvisionError(
                    f"the {label} archive is not what was expected"
                )
            for entry in [unpacked, *unpacked.rglob("*")]:
                if entry.is_dir() and not entry.is_symlink():
                    os.chmod(
                        entry, 0o755
                    )  # the extension's own user must be able to enter
            shutil.rmtree(target, ignore_errors=True)
            os.replace(unpacked, target)
        (target / DONE).write_text(version, encoding="utf-8")
        return target

    def _download(self, build: Build, archive: Path, label: str) -> None:
        if not build.url.startswith("https://"):
            raise RuntimeProvisionError(f"{label}: only https downloads are accepted")
        digest = hashlib.sha256()
        total = 0
        response = self._open(build.url)
        try:
            length = int(getattr(response, "headers", {}).get("Content-Length") or 0)
            progress.expect(length, f"Downloading {label}")
            with open(archive, "wb") as out:
                while chunk := response.read(1 << 20):  # type: ignore[attr-defined]
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise RuntimeProvisionError(
                            f"the {label} download is larger than expected"
                        )
                    digest.update(chunk)
                    out.write(chunk)
                    progress.advance(len(chunk))
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        if digest.hexdigest() != build.sha256:
            raise RuntimeProvisionError(
                f"the {label} download does not match the pinned SHA-256 ({digest.hexdigest()[:12]}...): refused"
            )

    # ---------------------------------------------------------------- packages

    def install_packages(
        self,
        requirement: RuntimeRequirement,
        runtime_dir: Path,
        package_dir: Path,
        *,
        title: str,
    ) -> None:
        """Install the packages the extension's lockfile pins, next to its code."""
        if not requirement.lockfile:
            return
        if requirement.name != "node":
            raise RuntimeProvisionError(
                f"{requirement.name}: packages are only supported for node for now"
            )
        lock = package_dir / requirement.lockfile
        if not lock.is_file():
            raise RuntimeProvisionError(
                f"{title}: the lockfile {requirement.lockfile} is not in the package"
            )
        check_node_lockfile(lock)
        manifest_dir = lock.parent
        if not (manifest_dir / "package.json").is_file():
            raise RuntimeProvisionError(
                f"{title}: package.json is missing next to the lockfile"
            )
        progress.phase(f"Installing the {requirement.name} packages of {title}")
        bin_dir = runtime_dir / "bin"
        cache = self.root / ".cache" / "npm"
        cache.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
            "HOME": str(cache.parent),
            "npm_config_cache": str(cache),
            "npm_config_registry": REGISTRY_HOSTS[0],
            "npm_config_update_notifier": "false",
        }
        result = subprocess.run(  # noqa: S603 - the framework we just verified, fixed arguments
            [
                str(bin_dir / "node"),
                str(
                    runtime_dir / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
                ),
                "ci",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
            ],
            cwd=str(manifest_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=NPM_TIMEOUT_SEC,
            check=False,
        )
        if result.returncode != 0:
            tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
            raise RuntimeProvisionError(
                f"{title}: installing the node packages failed: {' | '.join(tail)}"
            )

    # ----------------------------------------------------------------- cleaning

    def in_use(self, manifests: Iterable[Manifest]) -> set[tuple[str, str]]:
        """The ``(name, version)`` builds the given manifests resolve to."""
        used: set[tuple[str, str]] = set()
        for manifest in manifests:
            for requirement in manifest.requires.runtimes:
                try:
                    used.add(
                        (
                            requirement.name,
                            resolve(
                                requirement.name,
                                requirement.version,
                                catalog=self._catalog,
                            ),
                        )
                    )
                except RuntimeProvisionError:
                    continue
        return used

    def prune(self, manifests: Iterable[Manifest]) -> list[str]:
        """Remove every build no manifest needs. Returns what was removed (``name version``)."""
        used = self.in_use(manifests)
        removed: list[str] = []
        if not self.root.is_dir():
            return removed
        for name_dir in sorted(
            p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith(".")
        ):
            for version_dir in sorted(p for p in name_dir.iterdir() if p.is_dir()):
                if (name_dir.name, version_dir.name) in used:
                    continue
                shutil.rmtree(version_dir, ignore_errors=True)
                removed.append(f"{name_dir.name} {version_dir.name}")
            if not any(name_dir.iterdir()):
                name_dir.rmdir()
        return removed


def check_node_lockfile(lockfile: Path) -> None:
    """Refuse a lockfile that fetches from anywhere but the npm registry, or has no integrity."""
    try:
        data = json.loads(lockfile.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeProvisionError(f"{lockfile.name} is not readable JSON") from exc
    packages = data.get("packages")
    if not isinstance(packages, dict) or not packages:
        raise RuntimeProvisionError(
            f"{lockfile.name} lists no packages (lockfileVersion 2 or 3 is required)"
        )
    for key, entry in packages.items():
        if not key or not isinstance(entry, dict) or entry.get("link"):
            continue
        resolved = str(entry.get("resolved") or "")
        if resolved and not resolved.startswith(REGISTRY_HOSTS):
            raise RuntimeProvisionError(
                f"{lockfile.name}: {key} comes from {resolved[:60]!r}, not the npm registry"
            )
        if resolved and not entry.get("integrity"):
            raise RuntimeProvisionError(f"{lockfile.name}: {key} has no integrity hash")
