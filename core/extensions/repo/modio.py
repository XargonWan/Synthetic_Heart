"""mod.io as a repository: the community's extensions, published on the SyntH game page.

There is no address to give: the game is one (https://mod.io/g/synthetic-heart), and every
extension anybody publishes is a mod of it. This transport reads the game's public mod list
and builds, from it, the same index a repository serves as a file (``synth-repo.json``), so
everything above (choosing a version, the download, the checks, the update marks) is the
code every other repository goes through.

What an author publishes
    A mod is an extension when the active file of the mod carries, in its ``metadata_blob``,
    a JSON object that describes the package (``sha256`` and ``size`` are those of the
    extension's own zip, which may be what mod.io holds or, when mod.io's firewall refused
    that, the same zip inside a compressed one: the download takes it out and checks it)::

        {"synth": 1, "id": "yourname/hello", "version": "0.1.0",
         "sha256": "<64 hex digits of the zip>", "size": <bytes of the zip>,
         "core_api": ">=0.1,<1",
         "platform": "any", "capabilities": ["log"], "experimental": false,
         "authors": ["you"],
         "source_sha256": "<64 hex digits: the package's files without lib/>",
         "changelog": [{"version": "0.1.0", "date": "2026-12-01", "notes": ["First release."]}]}

    ``source_sha256`` and ``changelog`` are optional: they are what the catalog shows as "what
    is new" and what tells a changed extension from a rebuilt one. When they are not valid they
    are left out and the mod is still listed.

    ``scripts/publish_modio.py`` of the official repository writes it (and is meant to be
    used by anybody); a mod without it is a mod of something else and is not listed.

What it does *not* give
    A signature. mod.io vouches for nobody, so a repository of this kind is never trusted:
    the operator confirms each install, and the SHA-256 only guarantees that the file
    downloaded is the file listed. The installer still checks the archive and that the
    manifest inside says the id and version the listing claims, and installing grants
    nothing: the operator grants what the manifest declares.

Names it refuses
    ``official/...`` (the official extensions come from the official repository, signed), and
    an id that an older mod already claims (the first publisher of a name keeps it), so a
    later upload cannot pass for an extension that exists.
"""

from __future__ import annotations

import json
import logging
import os
import re
import zipfile
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from core.extensions.manifest import EXTENSION_ID_RE
from core.extensions.repo.index import (
    INDEX_NAME,
    MAX_PACKAGES,
    SCHEMA,
    SIGNATURE_NAME,
    IndexError_,
    parse_index,
)
from core.extensions.repo.transports import (
    TransportError,
    _https_stream,
    _write_stream,
)

logger = logging.getLogger(__name__)

#: The game: https://mod.io/g/synthetic-heart. Fixed, so a repository of this kind needs no
#: address.
MODIO_GAME_ID = 14888
MODIO_API_URL = "https://g-14888.modapi.io/v1"
#: The game's read-only key. mod.io hands it out to be shipped in a client: it can only list
#: and download what is public. Writing needs an account's token, which is never here.
MODIO_API_KEY = "1ab78e07809d00ba1b9da370371cad16"
#: What the repository is called when it is added with no name.
MODIO_NAME = "modio"
MODIO_LOCATION = "mod.io"

#: The reserved namespace: the official extensions are published signed, by the official
#: repository, and are never taken from here.
RESERVED_PUBLISHERS = frozenset({"official"})

_PAGE = 100
#: At most this many pages are read (a hard bound on one refresh).
_MAX_PAGES = max(1, MAX_PACKAGES // _PAGE)
_JSON_LIMIT = 8 * 1024 * 1024
#: A package sent inside a compressed zip can come out a little bigger than it went in (an
#: incompressible payload plus the wrapper's headers): the wrapper may exceed the package by
#: this much.
_WRAPPER_SLACK = 4 * 1024 * 1024
_FILE_NAME = re.compile(r"^mod-(\d+)-file-(\d+)\.zip$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def package_file_name(mod_id: int, file_id: int) -> str:
    """The repository path of one package: it names the mod and the file to download."""
    return f"mod-{mod_id}-file-{file_id}.zip"


def entry_for(mod: Mapping[str, Any]) -> dict[str, Any] | None:
    """The index entry of one mod, or ``None`` when it is not an extension (or not an
    acceptable one). Pure: ``mod`` is a mod.io mod object."""
    if not isinstance(mod, Mapping):
        return None
    # An API key only sees what is public, but do not rely on it.
    if mod.get("status", 1) != 1 or mod.get("visible", 1) != 1:
        return None
    modfile = mod.get("modfile")
    if not isinstance(modfile, Mapping):
        return None
    mod_id, file_id = mod.get("id"), modfile.get("id")
    size = modfile.get("filesize")
    if not all(
        isinstance(n, int) and not isinstance(n, bool) for n in (mod_id, file_id)
    ):
        return None
    try:
        blob = json.loads(modfile.get("metadata_blob") or "")
    except ValueError:
        return None
    if not isinstance(blob, dict) or blob.get("synth") != 1:
        return None
    ext_id, version, sha = blob.get("id"), blob.get("version"), blob.get("sha256")
    # The package's own size when the file mod.io holds is the package in a wrapper.
    if blob.get("size") is not None:
        size = blob.get("size")
    if not (
        isinstance(ext_id, str)
        and EXTENSION_ID_RE.match(ext_id)
        and isinstance(version, str)
        and isinstance(sha, str)
        and _SHA256.match(sha)
        and isinstance(size, int)
        and not isinstance(size, bool)
    ):
        return None
    if ext_id.split("/", 1)[0] in RESERVED_PUBLISHERS:
        return None

    def text(key: str) -> str:
        value = blob.get(key)
        return value if isinstance(value, str) else ""

    submitter = mod.get("submitted_by")
    authors = blob.get("authors")
    if not (isinstance(authors, list) and all(isinstance(a, str) for a in authors)):
        authors = (
            [submitter["username"]]
            if (
                isinstance(submitter, Mapping)
                and isinstance(submitter.get("username"), str)
            )
            else []
        )
    capabilities = blob.get("capabilities", [])
    if not (
        isinstance(capabilities, list) and all(isinstance(c, str) for c in capabilities)
    ):
        return None
    entry: dict[str, Any] = {
        "id": ext_id,
        "version": version,
        "file": package_file_name(mod_id, file_id),
        "size": size,
        "sha256": sha,
        "core_api": text("core_api"),
        "platform": text("platform") or "any",
        "name": str(mod.get("name") or ext_id),
        "description": str(mod.get("summary") or ""),
        "experimental": blob.get("experimental") is True,
        "capabilities": capabilities,
        "authors": authors,
    }
    if blob.get("kind") == "skins":
        entry["kind"] = "skins"
    # One entry at a time: a bad one is left out, it does not spoil the others.
    try:
        parse_index(json.dumps({"schema": SCHEMA, "packages": [entry]}).encode("utf-8"))
    except IndexError_ as exc:
        logger.info("mod.io: mod %s is not listed: %s", mod_id, exc)
        return None
    # What an author may add about the release: kept only when the index accepts it, so a
    # badly written changelog never costs the mod its place.
    extras = {k: blob[k] for k in ("source_sha256", "changelog") if k in blob}
    if extras:
        try:
            parse_index(
                json.dumps(
                    {"schema": SCHEMA, "packages": [{**entry, **extras}]}
                ).encode("utf-8")
            )
        except (IndexError_, TypeError, ValueError):
            logger.info(
                "mod.io: mod %s: its changelog or source hash is not valid, left out",
                mod_id,
            )
        else:
            entry.update(extras)
    return entry


def build_index(
    mods: Iterator[Mapping[str, Any]] | list[Mapping[str, Any]],
) -> dict[str, Any]:
    """The index of the mods given in the order mod.io lists them (oldest first): the first
    mod to claim an extension id keeps it."""
    packages: list[dict[str, Any]] = []
    owner: dict[str, int] = {}
    for mod in mods:
        entry = entry_for(mod)
        if entry is None:
            continue
        mod_id = int(mod["id"])
        if owner.setdefault(entry["id"], mod_id) != mod_id:
            logger.info(
                "mod.io: mod %s claims %s, which mod %s published first",
                mod_id,
                entry["id"],
                owner[entry["id"]],
            )
            continue
        packages.append(entry)
    return {
        "schema": SCHEMA,
        "name": "mod.io",
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packages": packages,
    }


def _take_the_package_out(downloaded: Path, dest: Path, limit: int) -> None:
    """Put the extension's zip at ``dest``.

    What mod.io holds is the package itself, or (when its firewall refused the plain file) the
    package as the only member of a compressed zip. Either way the caller checks the result's
    SHA-256 and size, so this only decides which of the two it is, never what is acceptable.
    A package is stored uncompressed and has ``synth-extension.toml`` at its root; a wrapper
    holds one ``.zip`` and nothing else. Anything else is left as it is, for that check to
    refuse."""
    try:
        bundle = zipfile.ZipFile(downloaded)
    except zipfile.BadZipFile:
        os.replace(downloaded, dest)
        return
    with bundle:
        members = [i for i in bundle.infolist() if not i.is_dir()]
        if (
            len(members) != 1
            or not members[0].filename.endswith(".zip")
            or "/" in members[0].filename
        ):
            os.replace(downloaded, dest)
            return
        member = members[0]
        if member.file_size > limit:
            raise TransportError(
                f"the package in the download is larger than {limit} bytes"
            )
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with bundle.open(member) as source, os.fdopen(fd, "wb") as out:
                copied = 0
                while chunk := source.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > limit:  # the header's size can lie
                        raise TransportError(
                            f"the package in the download is larger than {limit} bytes"
                        )
                    out.write(chunk)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


class ModioTransport:
    """The Synthetic Heart game on mod.io, read as a repository (see the module docs)."""

    def __init__(
        self,
        *,
        api_base: str = "",
        api_key: str = "",
        timeout: float = 60.0,
        allow_loopback_http: bool = False,
    ) -> None:
        self._api = (
            api_base
            or os.environ.get("SYNTH_MODIO_API_URL", "").strip()
            or MODIO_API_URL
        ).rstrip("/")
        self._key = (
            api_key
            or os.environ.get("SYNTH_MODIO_API_KEY", "").strip()
            or MODIO_API_KEY
        )
        self._timeout = timeout
        self._loopback = allow_loopback_http

    def describe(self) -> str:
        return "mod.io/g/synthetic-heart"

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        query = urlencode({"api_key": self._key, **params})
        url = f"{self._api}{path}?{query}"
        try:
            data = json.loads(
                b"".join(
                    _https_stream(
                        url,
                        _JSON_LIMIT,
                        timeout=self._timeout,
                        allow_loopback_http=self._loopback,
                    )
                )
            )
        except ValueError as exc:
            raise TransportError("mod.io answered with something unreadable") from exc
        except TransportError as exc:
            # The URL carries the key: the message must not.
            raise TransportError(f"mod.io: {exc}") from exc
        if not isinstance(data, dict):
            raise TransportError("mod.io answered with something unexpected")
        return data

    def _mods(self) -> Iterator[Mapping[str, Any]]:
        offset = 0
        for _ in range(_MAX_PAGES):
            page = self._get(
                f"/games/{MODIO_GAME_ID}/mods",
                _limit=_PAGE,
                _offset=offset,
                _sort="id",
            )
            rows = page.get("data")
            if not isinstance(rows, list) or not rows:
                return
            yield from (row for row in rows if isinstance(row, dict))
            offset += len(rows)
            total = page.get("result_total")
            if isinstance(total, int) and offset >= total:
                return

    def read(self, relpath: str, limit: int) -> bytes:
        if relpath == SIGNATURE_NAME:
            raise TransportError("mod.io does not sign its listing")
        if relpath != INDEX_NAME:
            raise TransportError(f"{relpath!r} is not in the mod.io repository")
        data = json.dumps(build_index(self._mods())).encode("utf-8")
        if len(data) > limit:
            raise TransportError(f"the mod.io listing is larger than {limit} bytes")
        return data

    def fetch(self, relpath: str, dest: Path, limit: int) -> None:
        found = _FILE_NAME.match(relpath)
        if not found:
            raise TransportError(f"{relpath!r} is not a mod.io package")
        mod_id, file_id = found.groups()
        modfile = self._get(f"/games/{MODIO_GAME_ID}/mods/{mod_id}/files/{file_id}")
        download = modfile.get("download")
        url = download.get("binary_url") if isinstance(download, dict) else None
        if not isinstance(url, str) or not url:
            raise TransportError(f"mod.io gave no download for {relpath!r}")
        # The address is short-lived and made for this download: it is asked for now, and
        # never kept in the listing. What the bytes must be is decided by the caller.
        part = dest.with_name(dest.name + ".part")
        try:
            _write_stream(
                _https_stream(
                    url,
                    limit + _WRAPPER_SLACK,
                    timeout=self._timeout,
                    allow_loopback_http=self._loopback,
                ),
                part,
            )
            _take_the_package_out(part, dest, limit)
        finally:
            part.unlink(missing_ok=True)

    def refresh(self) -> None:
        return None
