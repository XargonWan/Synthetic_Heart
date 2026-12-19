"""Frameworks an extension runs on (Node.js...): declared in the manifest, fetched by the Core from
pinned official builds, shared, and removed with the last extension that needs them."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest

from core.extensions.manifest import ManifestError, RuntimeRequirement
from core.extensions.manifest import parse_manifest_text as parse_manifest
from core.extensions.repo import progress
from core.extensions.repo.installer import InstallError
from core.extensions.repo.pack import pack_extension
from core.extensions.repo.runtimes import (
    Build,
    RuntimeProvisionError,
    RuntimeStore,
    check_node_lockfile,
    resolve,
)
from core.extensions.sandbox import RuntimeLayout, ResourceLimits, build_environment
from tests.test_extensions_repo import Repo, add_repo, installer, make_source


@pytest.fixture
def tmp_repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo", tmp_path)


FAKE_NODE = """#!/bin/sh
echo "$@" > "$PWD/.npm-args"
if [ "$2" = "ci" ]; then
  mkdir -p node_modules/leftpad && echo ok > node_modules/leftpad/index.js
fi
exit ${FAKE_NODE_EXIT:-0}
"""


def fake_tar(version: str = "1.0.0") -> bytes:
    """A tiny stand-in for a Node.js build: ``fakenode-<v>/bin/node`` runs as ``node npm-cli.js ci``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as bundle:

        def add(name: str, data: bytes, mode: int) -> None:
            info = tarfile.TarInfo(f"fakenode-{version}/{name}")
            info.size = len(data)
            info.mode = mode
            bundle.addfile(info, io.BytesIO(data))

        add("bin/node", FAKE_NODE.encode(), 0o755)
        add("lib/node_modules/npm/bin/npm-cli.js", b"// npm", 0o644)
        add("README", b"fake", 0o644)
    return buffer.getvalue()


class Served(io.BytesIO):
    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


def catalog(
    version: str = "1.0.0", *, data: bytes | None = None, sha: str | None = None
) -> tuple[dict[str, Any], Any, list[str]]:
    payload = data if data is not None else fake_tar(version)
    digest = sha or hashlib.sha256(payload).hexdigest()
    cat = {
        "node": {
            version: {
                "linux-x64": Build(
                    f"https://example.invalid/fakenode-{version}.tar.xz",
                    digest,
                    f"fakenode-{version}",
                )
            }
        }
    }
    asked: list[str] = []

    def opener(url: str) -> Served:
        asked.append(url)
        return Served(payload)

    return cat, opener, asked


def store(tmp_path: Path, **kw: Any) -> tuple[RuntimeStore, list[str]]:
    cat, opener, asked = catalog(**kw)
    return RuntimeStore(
        tmp_path / "runtimes", catalog=cat, opener=opener, platform_name="linux-x64"
    ), asked


NODE = RuntimeRequirement("node", ">=1,<2")


# --------------------------------------------------------------------- manifest


def manifest_text(extra: str) -> str:
    return f"""
[extension]
id = "dev/world"
name = "World"
description = "x"

[[changelog]]
version = "1.0.0"
date = "2026-01-01"
notes = ["x"]

[compat]
core_api = ">=0.1,<1"

[entry]
module = "ext_main"

{extra}
"""


def test_an_extension_declares_the_frameworks_it_runs_on() -> None:
    manifest = parse_manifest(
        manifest_text(
            '[[requires.runtimes]]\nname = "node"\nversion = ">=22,<23"\nlockfile = "bridge/package-lock.json"\n'
        )
    )
    assert manifest.requires.runtimes == (
        RuntimeRequirement("node", ">=22,<23", "bridge/package-lock.json"),
    )


@pytest.mark.parametrize(
    "extra",
    [
        '[[requires.runtimes]]\nname = "Node"\n',
        '[[requires.runtimes]]\nname = "node"\nversion = "banana"\n',
        '[[requires.runtimes]]\nname = "node"\nlockfile = "../x.json"\n',
        '[[requires.runtimes]]\nname = "node"\nlockfile = "/abs.json"\n',
        '[[requires.runtimes]]\nname = "node"\n[[requires.runtimes]]\nname = "node"\n',
        '[[requires.runtimes]]\nname = "node"\nurl = "https://evil.example/node.tgz"\n',
        '[[requires.runtimes]]\nversion = ">=1"\n',
    ],
)
def test_a_bad_framework_declaration_is_refused(extra: str) -> None:
    with pytest.raises(ManifestError):
        parse_manifest(manifest_text(extra))


def test_an_extension_cannot_name_where_to_download_from() -> None:
    with pytest.raises(ManifestError, match="url"):
        parse_manifest(
            manifest_text('[[requires.runtimes]]\nname = "node"\nurl = "https://x/y"\n')
        )


# ---------------------------------------------------------------------- catalog


def test_the_newest_catalogued_version_that_fits_is_the_one() -> None:
    cat = {"node": {"22.1.0": {}, "22.9.0": {}, "23.0.0": {}}}
    assert resolve("node", ">=22,<23", catalog=cat) == "22.9.0"
    assert resolve("node", "", catalog=cat) == "23.0.0"
    with pytest.raises(RuntimeProvisionError, match="no node version"):
        resolve("node", ">=24", catalog=cat)
    with pytest.raises(RuntimeProvisionError, match="not one this SyntH can provide"):
        resolve("ruby", "", catalog=cat)


def test_the_real_catalog_pins_a_hash_for_every_build_and_only_official_https_sites() -> (
    None
):
    from core.extensions.repo.runtimes import CATALOG

    for versions in CATALOG.values():
        for builds in versions.values():
            for build in builds.values():
                assert build.url.startswith("https://nodejs.org/dist/")
                assert len(build.sha256) == 64 and int(build.sha256, 16) >= 0


# ----------------------------------------------------------------------- fetch


def test_a_framework_is_downloaded_once_verified_and_named_in_the_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtimes, asked = store(tmp_path)
    phases: list[str] = []
    monkeypatch.setattr(progress, "phase", phases.append)
    seen: list[tuple[int, str]] = []
    monkeypatch.setattr(
        progress, "expect", lambda size, phase: seen.append((size, phase))
    )
    got = runtimes.fetch(NODE)
    assert (
        got == tmp_path / "runtimes" / "node" / "1.0.0"
        and (got / "bin" / "node").is_file()
    )
    assert seen[0][1] == "Downloading node 1.0.0" and seen[0][0] > 0
    assert "Unpacking node 1.0.0" in phases
    assert (
        got / "bin"
    ).stat().st_mode & 0o555 == 0o555  # the extension's own user can enter it
    assert runtimes.path(NODE) == got
    assert (
        runtimes.fetch(NODE) == got and len(asked) == 1
    )  # a second extension reuses it


def test_a_download_that_is_not_the_pinned_build_is_refused_and_leaves_nothing(
    tmp_path: Path,
) -> None:
    runtimes, _ = store(tmp_path, sha="0" * 64)
    with pytest.raises(
        RuntimeProvisionError, match="does not match the pinned SHA-256"
    ):
        runtimes.fetch(NODE)
    assert runtimes.path(NODE) is None
    assert not [
        p for p in (tmp_path / "runtimes").rglob("*") if p.name == ".synth-complete"
    ]


def test_only_https_downloads_are_accepted(tmp_path: Path) -> None:
    cat = {
        "node": {
            "1.0.0": {"linux-x64": Build("http://nodejs.org/x.tar.xz", "0" * 64, "x")}
        }
    }
    runtimes = RuntimeStore(
        tmp_path / "r",
        catalog=cat,
        opener=lambda url: Served(b""),
        platform_name="linux-x64",
    )
    with pytest.raises(RuntimeProvisionError, match="only https"):
        runtimes.fetch(NODE)


def test_a_platform_with_no_official_build_says_so(tmp_path: Path) -> None:
    cat, opener, _ = catalog()
    runtimes = RuntimeStore(
        tmp_path / "r", catalog=cat, opener=opener, platform_name="win32-x64"
    )
    with pytest.raises(
        RuntimeProvisionError, match="no official node 1.0.0 build for this platform"
    ):
        runtimes.fetch(NODE)


def test_an_unfinished_unpacking_is_never_used(tmp_path: Path) -> None:
    runtimes, _ = store(tmp_path)
    half = tmp_path / "runtimes" / "node" / "1.0.0"
    (half / "bin").mkdir(parents=True)
    assert runtimes.path(NODE) is None  # no completion marker
    assert (runtimes.fetch(NODE) / ".synth-complete").is_file()


# --------------------------------------------------------------------- packages


def lockfile(tmp_path: Path, packages: dict[str, Any]) -> Path:
    path = tmp_path / "package-lock.json"
    path.write_text(
        json.dumps({"lockfileVersion": 3, "packages": packages}), encoding="utf-8"
    )
    return path


GOOD = {
    "": {"name": "bridge"},
    "node_modules/mineflayer": {
        "version": "4.0.0",
        "resolved": "https://registry.npmjs.org/mineflayer/-/mineflayer-4.0.0.tgz",
        "integrity": "sha512-abc",
    },
}


def test_a_lockfile_from_the_npm_registry_with_hashes_is_accepted(
    tmp_path: Path,
) -> None:
    check_node_lockfile(lockfile(tmp_path, GOOD))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda p: p["node_modules/mineflayer"].update(
                resolved="https://evil.example/m.tgz"
            ),
            "not the npm registry",
        ),
        (
            lambda p: p["node_modules/mineflayer"].update(
                resolved="git+ssh://git@github.com/x/y.git"
            ),
            "not the npm registry",
        ),
        (lambda p: p["node_modules/mineflayer"].pop("integrity"), "no integrity hash"),
    ],
)
def test_a_lockfile_that_fetches_from_elsewhere_or_without_a_hash_is_refused(
    tmp_path: Path, change: Any, message: str
) -> None:
    packages = json.loads(json.dumps(GOOD))
    change(packages)
    with pytest.raises(RuntimeProvisionError, match=message):
        check_node_lockfile(lockfile(tmp_path, packages))


def test_packages_are_installed_from_the_lockfile_without_running_their_scripts(
    tmp_path: Path,
) -> None:
    runtimes, _ = store(tmp_path)
    package = tmp_path / "pkg"
    (package / "bridge").mkdir(parents=True)
    (package / "bridge" / "package.json").write_text("{}", encoding="utf-8")
    lockfile_path = package / "bridge" / "package-lock.json"
    lockfile_path.write_text(
        json.dumps({"lockfileVersion": 3, "packages": GOOD}), encoding="utf-8"
    )
    requirement = RuntimeRequirement("node", ">=1,<2", "bridge/package-lock.json")
    runtimes.install_packages(
        requirement, runtimes.fetch(requirement), package, title="World"
    )
    assert (package / "bridge" / "node_modules" / "leftpad" / "index.js").is_file()
    args = (package / "bridge" / ".npm-args").read_text().split()
    assert args[1:] == ["ci", "--ignore-scripts", "--no-audit", "--no-fund"]


def test_a_failed_package_install_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtimes, _ = store(tmp_path)
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "package.json").write_text("{}", encoding="utf-8")
    (package / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": GOOD}), encoding="utf-8"
    )
    requirement = RuntimeRequirement("node", ">=1,<2", "package-lock.json")
    runtime_dir = runtimes.fetch(requirement)
    (runtime_dir / "bin" / "node").write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    with pytest.raises(
        RuntimeProvisionError, match="installing the node packages failed: boom"
    ):
        runtimes.install_packages(requirement, runtime_dir, package, title="World")


# ---------------------------------------------------------- the whole install


def source_with_node(tmp_path: Path, ext_id: str, *, lock: bool = True) -> Path:
    files: dict[str, bytes] = {}
    if lock:
        files["package.json"] = b"{}"
        files["package-lock.json"] = json.dumps(
            {"lockfileVersion": 3, "packages": GOOD}
        ).encode()
    src = make_source(tmp_path, ext_id, extra_files=files)
    manifest = src / "synth-extension.toml"
    manifest.write_text(
        manifest.read_text()
        + '\n[[requires.runtimes]]\nname = "node"\nversion = ">=1,<2"\n'
        + ('lockfile = "package-lock.json"\n' if lock else ""),
        encoding="utf-8",
    )
    return src


def publish(tmp_repo: Repo, tmp_path: Path, *ext_ids: str, lock: bool = True) -> None:
    for ext_id in ext_ids:
        pack_extension(
            source_with_node(tmp_path / "srcs", ext_id, lock=lock),
            tmp_repo.dir,
            bundle_libs=False,
        )
    tmp_repo.publish()


def with_store(tmp_path: Path, **kw: Any):  # type: ignore[no-untyped-def]
    inst = installer(tmp_path)
    cat, opener, asked = catalog(**kw)
    inst.runtimes = RuntimeStore(
        inst.root / "runtimes", catalog=cat, opener=opener, platform_name="linux-x64"
    )
    return inst, asked


def test_installing_an_extension_fetches_its_framework_and_its_packages(
    tmp_repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish(tmp_repo, tmp_path, "dev/world")
    inst, asked = with_store(tmp_path)
    add_repo(inst, tmp_repo)
    phases: list[str] = []
    monkeypatch.setattr(progress, "phase", phases.append)
    seen: list[str] = []
    monkeypatch.setattr(progress, "expect", lambda size, phase: seen.append(phase))
    inst.install("dev/world")
    assert "Downloading node 1.0.0" in seen
    assert "Installing the node packages of World" in phases
    assert (
        inst.install_dir("dev/world") / "node_modules" / "leftpad" / "index.js"
    ).is_file()
    assert (inst.root / "runtimes" / "node" / "1.0.0" / ".synth-complete").is_file()
    assert len(asked) == 1


def test_two_extensions_share_one_copy_and_it_goes_with_the_last(
    tmp_repo: Repo, tmp_path: Path
) -> None:
    publish(tmp_repo, tmp_path, "dev/one", "dev/two")
    inst, asked = with_store(tmp_path)
    add_repo(inst, tmp_repo)
    inst.install("dev/one")
    inst.install("dev/two")
    assert len(asked) == 1, "downloaded once for both"
    folder = inst.root / "runtimes" / "node" / "1.0.0"
    inst.remove("dev/one")
    assert folder.is_dir(), "still needed by the other"
    inst.remove("dev/two")
    assert not (inst.root / "runtimes" / "node").exists(), "nobody uses it: cleaned"


def test_a_framework_that_cannot_be_trusted_stops_the_install_before_anything_changes(
    tmp_repo: Repo, tmp_path: Path
) -> None:
    publish(tmp_repo, tmp_path, "dev/world")
    inst, _ = with_store(tmp_path, sha="f" * 64)
    add_repo(inst, tmp_repo)
    with pytest.raises(InstallError, match="pinned SHA-256"):
        inst.install("dev/world")
    assert not inst.install_dir("dev/world").exists()
    assert "dev/world" not in inst.state.load().extensions
    assert not (inst.root / "runtimes" / "node" / "1.0.0").exists()


def test_a_package_install_that_fails_leaves_the_old_version_in_place(
    tmp_repo: Repo, tmp_path: Path
) -> None:
    publish(tmp_repo, tmp_path, "dev/world")
    inst, _ = with_store(tmp_path)
    add_repo(inst, tmp_repo)
    inst.install("dev/world")
    # a newer version whose lockfile points off the registry
    bad = source_with_node(tmp_path / "bad", "dev/world")
    changelog = bad / "synth-extension.toml"
    changelog.write_text(
        changelog.read_text().replace('version = "1.0.0"', 'version = "1.1.0"', 1),
        encoding="utf-8",
    )
    evil = json.loads(json.dumps(GOOD))
    evil["node_modules/mineflayer"]["resolved"] = "https://evil.example/m.tgz"
    (bad / "package-lock.json").write_text(
        json.dumps({"lockfileVersion": 3, "packages": evil}), encoding="utf-8"
    )
    pack_extension(bad, tmp_repo.dir, bundle_libs=False)
    tmp_repo.publish()
    inst.refresh = None  # type: ignore[attr-defined]
    with pytest.raises(InstallError, match="not the npm registry"):
        inst.update("dev/world")
    assert inst.state.load().extensions["dev/world"].version == "1.0.0"
    assert (inst.install_dir("dev/world") / "node_modules" / "leftpad").is_dir()


# ------------------------------------------------------------------- the process


def test_the_extension_is_told_where_its_framework_is(tmp_path: Path) -> None:
    env = build_environment(
        "dev/world",
        tmp_path / "data",
        "ext_main:main",
        ResourceLimits(),
        {"node": tmp_path / "runtimes" / "node" / "1.0.0"},
    )
    assert env["SYNTH_RUNTIME_NODE"] == str(tmp_path / "runtimes" / "node" / "1.0.0")
    assert "SYNTH_RUNTIME_NODE" not in build_environment(
        "dev/world", tmp_path / "data", "ext_main:main", ResourceLimits()
    )
    assert RuntimeLayout(tmp_path).runtimes_dir == tmp_path / "runtimes"
