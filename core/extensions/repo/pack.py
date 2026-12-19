"""Building packages and repositories (for authors and publishers).

``pack_extension`` turns an extension directory into one uncompressed archive, with
its Python libraries inside (``lib/``, built from the manifest's requirements) so
installing needs no network and no build tools. Entries are sorted and timestamped
with a fixed date: packing the same tree twice gives the same file, hence the same
SHA-256.

``build_index`` scans a repository directory for archives and writes the signed index.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from core.extensions.archive import (
    archive_sha256,
    archive_source_sha256,
    read_archive_manifest,
)
from core.extensions.manifest import MANIFEST_FILENAME, Manifest, load_manifest
from core.extensions.repo.index import (
    INDEX_NAME,
    MAX_INDEX_RELEASES,
    MAX_SCREENSHOT_BYTES,
    MAX_SCREENSHOTS,
    SCREENSHOT_SUFFIXES,
    SCHEMA,
    SIGNATURE_NAME,
    parse_index,
    sign_index,
)
from core.extensions.repo.installer import host_platform

ARCHIVE_SUFFIX = ".synthx"
#: Files and folders that never belong in a package.
_SKIP_NAMES = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "tests",
    ".DS_Store",
    "node_modules",
}
_SKIP_SUFFIXES = (".pyc", ".pyo", ".swp", ".orig")
#: An extension may keep what builds its files next to them (a client's sources, a build
#: script) and say so here: one path per line, relative to the extension, a folder or a file,
#: ``#`` for a comment. What is listed is not packed. ``node_modules`` never is.
PACKIGNORE = ".packignore"
#: Compiled libraries make a package specific to one platform.
_NATIVE_SUFFIXES = (".so", ".pyd", ".dylib", ".dll")
_FIXED_DATE = (2020, 1, 1, 0, 0, 0)


class PackError(RuntimeError):
    """A package or index could not be built."""


def packignore(source: Path) -> set[str]:
    """The paths the extension's ``.packignore`` keeps out of its package."""
    try:
        lines = (source / PACKIGNORE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {
        line.strip().strip("/")
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    }


def _wanted(path: Path, root: Path) -> bool:
    relative = path.relative_to(root)
    if any(part in _SKIP_NAMES for part in relative.parts):
        return False
    return not path.name.endswith(_SKIP_SUFFIXES)


def build_libs(manifest: Manifest, target: Path) -> None:
    """Install the manifest's Python requirements into ``target`` (``lib/``)."""
    if not manifest.python_requirements:
        return
    uv = shutil.which("uv")
    if uv is None:
        raise PackError("uv is needed to build an extension's lib/ (it is not on PATH)")
    done = subprocess.run(
        [uv, "pip", "install", "--target", str(target), *manifest.python_requirements],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise PackError(f"building lib/ failed: {done.stderr.strip()[-400:]}")


def pack_extension(
    source: Path, repo_dir: Path, *, bundle_libs: bool = True
) -> tuple[Path, Manifest]:
    """Pack ``source`` into ``repo_dir/packages/<publisher>/<name>-<version>.synthx``."""
    manifest = load_manifest(source / MANIFEST_FILENAME)
    if not manifest.changelog:
        raise PackError(
            f"{source / MANIFEST_FILENAME} has no [[changelog]]: the version of an extension is "
            "its newest changelog entry, so one is needed to build a package"
        )
    with tempfile.TemporaryDirectory(prefix="synth-pack-") as scratch:
        tree = Path(scratch) / "tree"
        listed = packignore(source)

        def ignored(directory: str, names: list[str]) -> list[str]:
            relative = Path(directory).relative_to(source).as_posix()
            base = "" if relative == "." else relative + "/"
            return [
                n
                for n in names
                if n in _SKIP_NAMES
                or n == PACKIGNORE
                or n.endswith(_SKIP_SUFFIXES)
                or base + n in listed
            ]

        shutil.copytree(source, tree, ignore=ignored, symlinks=False)
        if bundle_libs:
            shutil.rmtree(tree / "lib", ignore_errors=True)
            build_libs(manifest, tree / "lib")
        publisher, _, name = manifest.id.partition("/")
        out_dir = repo_dir / "packages" / publisher
        out_dir.mkdir(parents=True, exist_ok=True)
        archive = out_dir / f"{name}-{manifest.version}{ARCHIVE_SUFFIX}"
        files = sorted(p for p in tree.rglob("*") if p.is_file() and not p.is_symlink())
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as bundle:
            for path in files:
                relative = path.relative_to(tree).as_posix()
                info = zipfile.ZipInfo(relative, date_time=_FIXED_DATE)
                info.compress_type = zipfile.ZIP_STORED
                executable = path.stat().st_mode & 0o100
                info.external_attr = (0o755 if executable else 0o644) << 16
                bundle.writestr(info, path.read_bytes())
    # The result must pass the checks the installer will apply.
    read_archive_manifest(archive)
    return archive, manifest


def _platform_of(archive: Path) -> str:
    with zipfile.ZipFile(archive) as bundle:
        native = any(n.endswith(_NATIVE_SUFFIXES) for n in bundle.namelist())
    return host_platform() if native else "any"


def _publish_screenshots(archive: Path, repo_dir: Path) -> list[dict[str, object]]:
    """Put the pictures of the archive's ``screenshots/`` folder next to it as files of the
    repository (``<archive name>--<file name>``) and describe them for the index, in the
    order of their file names. A picture that is too big, not a picture, or beyond the
    limit is left out."""
    import hashlib

    from core.extensions.repo.previews import fit, preview_name

    published: list[dict[str, object]] = []
    with zipfile.ZipFile(archive) as bundle:
        # A skin's own preview is its first picture (shrunk if it is too big).
        pictures: list[tuple[str, bytes]] = []
        for skin in read_archive_manifest(archive).provides.skins:
            member = preview_name(bundle.namelist(), skin.path)
            if member is None:
                continue
            fitted = fit(bundle.read(member), Path(member).suffix.lower())
            if fitted is None:
                # Never silently: a skin without its picture looks like a bug in the
                # catalog. Usually a too big preview and no Pillow to shrink it.
                print(
                    f"WARNING: the preview {member} of {archive.name} is not published: it"
                    " cannot be made small enough (is Pillow available to the packer?)",
                    file=sys.stderr,
                )
                continue
            pictures.append((f"{skin.name}-preview{fitted[1]}", fitted[0]))
        names = sorted(
            info.filename
            for info in bundle.infolist()
            if not info.is_dir()
            and info.filename.startswith("screenshots/")
            and info.filename.count("/") == 1
            and info.filename.lower().endswith(SCREENSHOT_SUFFIXES)
            and 0 < info.file_size <= MAX_SCREENSHOT_BYTES
        )
        pictures.extend((name.split("/", 1)[1], bundle.read(name)) for name in names)
        for name, data in pictures[:MAX_SCREENSHOTS]:
            plain = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
            target = archive.with_name(f"{archive.stem}--{plain}")
            target.write_bytes(data)
            published.append(
                {
                    "file": target.relative_to(repo_dir).as_posix(),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                }
            )
    return published


def build_index(
    repo_dir: Path,
    *,
    name: str,
    private_key: bytes | None = None,
    default_install: tuple[str, ...] = (),
    url_base: str = "",
    url_above: int = 0,
    suffixes: tuple[str, ...] = (ARCHIVE_SUFFIX,),
) -> Path:
    """Write ``synth-repo.json`` (and its signature) for the archives in ``repo_dir``.

    ``url_base`` and ``url_above``: a package larger than ``url_above`` bytes is
    listed with ``url = url_base + <file name>`` (a release asset), because a Git host
    refuses files that big; the package does not have to be committed.
    """
    if url_base and not url_base.endswith("/"):
        url_base += "/"
    packages = []
    archives = sorted(
        {p for suffix in suffixes for p in repo_dir.rglob(f"*{suffix}") if p.is_file()}
    )
    for archive in archives:
        try:
            manifest = read_archive_manifest(archive)
        except Exception as exc:  # noqa: BLE001 - report which file is bad
            raise PackError(f"{archive}: {exc}") from exc
        packages.append(
            {
                "id": manifest.id,
                "version": manifest.version,
                "file": archive.relative_to(repo_dir).as_posix(),
                "size": archive.stat().st_size,
                "sha256": archive_sha256(archive),
                "core_api": manifest.core_api,
                "platform": _platform_of(archive),
                "name": manifest.name,
                "description": manifest.description,
                "experimental": manifest.experimental,
                "default_install": manifest.id in default_install,
                "source_sha256": archive_source_sha256(archive),
                "changelog": [
                    {"version": e.version, "date": e.date, "notes": list(e.notes)}
                    for e in manifest.changelog[:MAX_INDEX_RELEASES]
                ],
                **(
                    {"url": url_base + archive.name}
                    if url_base and url_above and archive.stat().st_size > url_above
                    else {}
                ),
                "capabilities": list(manifest.permissions.capabilities),
                "authors": list(manifest.authors),
                **({"kind": "skins"} if manifest.kind == "skins" else {}),
                **(
                    {"renderer": manifest.provides.renderer.format}
                    if manifest.provides.renderer
                    else {}
                ),
                **(
                    {
                        "renderers": sorted(
                            {f for s in manifest.provides.skins for f in s.renderers}
                        )
                    }
                    if manifest.provides.skins
                    else {}
                ),
                **(
                    {"screenshots": shots}
                    if (shots := _publish_screenshots(archive, repo_dir))
                    else {}
                ),
            }
        )
    unknown = sorted(set(default_install) - {p["id"] for p in packages})
    if unknown:
        raise PackError(
            f"default_install names packages that are not here: {', '.join(unknown)}"
        )
    document = {
        "schema": SCHEMA,
        "name": name,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packages": packages,
    }
    raw = json.dumps(document, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    parse_index(raw)  # never write an index the installer would refuse
    index_path = repo_dir / INDEX_NAME
    index_path.write_bytes(raw)
    signature_path = repo_dir / SIGNATURE_NAME
    if private_key is not None:
        signature_path.write_bytes(sign_index(raw, private_key))
    else:
        signature_path.unlink(missing_ok=True)
    return index_path


#: A release asset is a plain zip named after its extension.
RELEASE_SUFFIX = ".zip"


def release_asset_name(manifest: Manifest) -> str:
    """``official-telegram.zip`` for ``official/telegram``: the version is inside the
    package (its manifest), never in the name, because the release is rolling."""
    publisher, _, name = manifest.id.partition("/")
    return f"{publisher}-{name}{RELEASE_SUFFIX}"


def build_release(
    sources: Sequence[Path],
    out_dir: Path,
    *,
    name: str,
    private_key: bytes | None = None,
    default_install: tuple[str, ...] = (),
    bundle_libs: bool = True,
) -> list[Path]:
    """Pack every source into ``out_dir`` as one ``<publisher>-<name>.zip`` and write the
    signed catalog (``synth-repo.json`` and ``.sig``) beside them.

    That directory is exactly what a rolling GitHub release carries: each package is an
    asset of its own, the catalog is an asset, and the index names every package by its
    asset name, so a repository of kind ``github`` needs nothing else. Returns the
    files to upload.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob(f"*{RELEASE_SUFFIX}"):
        stale.unlink()
    for stale in out_dir.glob("*--*"):  # the pictures of an earlier build
        stale.unlink()
    assets: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="synth-release-") as scratch:
        for source in sources:
            archive, manifest = pack_extension(
                source, Path(scratch), bundle_libs=bundle_libs
            )
            target = out_dir / release_asset_name(manifest)
            if target in assets:
                raise PackError(f"two sources are both {manifest.id}")
            shutil.copyfile(archive, target)
            assets.append(target)
    index = build_index(
        out_dir,
        name=name,
        private_key=private_key,
        default_install=default_install,
        suffixes=(RELEASE_SUFFIX,),
    )
    assets.extend(sorted(out_dir.glob("*--*")))  # the pictures of the extensions
    assets.append(index)
    signature = out_dir / SIGNATURE_NAME
    if signature.is_file():
        assets.append(signature)
    return assets
