"""mod.io as a repository: the game's mods read as an index, and installed like any package.

A fake mod.io (a small HTTP server) stands in for the network: it lists mods, answers the
file lookup and serves the download from "a CDN" on another host name.
"""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import threading
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from core.extensions.repo import index as repo_index
from core.extensions.repo.config import ConfigError, RepoStore, modio_repository
from core.extensions.repo.installer import Installer, UntrustedRepository
from core.extensions.repo.modio import (
    MODIO_GAME_ID,
    ModioTransport,
    build_index,
    entry_for,
    package_file_name,
)
from core.extensions.repo.pack import build_release
from core.extensions.repo.transports import TransportError, guess_kind
from tests.test_extensions_repo import make_source

KEY = "test-key"
SHA = "a" * 64


def mod(
    mod_id: int, ext_id: str, version: str = "1.0.0", **over: Any
) -> dict[str, Any]:
    blob = {
        "synth": 1,
        "id": ext_id,
        "version": version,
        "sha256": SHA,
        **over.pop("blob", {}),
    }
    row = {
        "id": mod_id,
        "status": 1,
        "visible": 1,
        "name": ext_id.split("/")[1].title(),
        "summary": "what it does",
        "submitted_by": {"username": "Somebody"},
        "modfile": {
            "id": mod_id * 10,
            "filesize": 1234,
            "metadata_blob": json.dumps(blob),
        },
    }
    row.update(over)
    return row


class TestEntry:
    def test_a_mod_with_a_synth_blob_is_an_entry(self) -> None:
        entry = entry_for(
            mod(5, "acme/hello", blob={"capabilities": ["log"], "core_api": ">=0.1"})
        )
        assert entry is not None
        assert entry["id"] == "acme/hello" and entry["version"] == "1.0.0"
        assert entry["file"] == package_file_name(5, 50) == "mod-5-file-50.zip"
        assert entry["capabilities"] == ["log"] and entry["authors"] == ["Somebody"]
        assert entry["name"] == "Hello" and entry["description"] == "what it does"

    def test_the_changelog_and_the_source_hash_of_the_blob_reach_the_entry(
        self,
    ) -> None:
        notes = [{"version": "1.0.0", "date": "2026-12-01", "notes": ["It works."]}]
        entry = entry_for(
            mod(5, "acme/hello", blob={"source_sha256": "b" * 64, "changelog": notes})
        )
        assert entry is not None
        assert entry["source_sha256"] == "b" * 64 and entry["changelog"] == notes

    @pytest.mark.parametrize(
        "extras",
        [
            {"source_sha256": "nope"},
            {"changelog": "not a list"},
            {"changelog": [{"version": "1"}]},
        ],
    )
    def test_a_bad_changelog_is_left_out_and_the_mod_stays_listed(
        self, extras: dict[str, Any]
    ) -> None:
        entry = entry_for(mod(5, "acme/hello", blob=extras))
        assert entry is not None and entry["id"] == "acme/hello"
        assert "source_sha256" not in entry and "changelog" not in entry

    @pytest.mark.parametrize(
        "broken",
        [
            {"modfile": None},
            {"modfile": {"id": 1, "filesize": 5, "metadata_blob": "not json"}},
            {"modfile": {"id": 1, "filesize": 5, "metadata_blob": "{}"}},
            {"modfile": {"id": 1, "filesize": 5, "metadata_blob": '{"synth": 2}'}},
            {"status": 0},
            {"visible": 0},
        ],
    )
    def test_anything_else_is_not_listed(self, broken: dict[str, Any]) -> None:
        assert entry_for(mod(5, "acme/hello", **broken)) is None

    @pytest.mark.parametrize(
        "blob",
        [
            {"sha256": "short"},
            {"sha256": "A" * 64},
            {"id": "no-publisher"},
            {"id": "../etc/passwd"},
            {"version": "not a version"},
            {"core_api": "garbage"},
            {"capabilities": "log"},
        ],
    )
    def test_a_malformed_blob_is_left_out(self, blob: dict[str, Any]) -> None:
        assert entry_for(mod(5, "acme/hello", blob=blob)) is None

    def test_the_official_namespace_is_never_taken_from_here(self) -> None:
        assert entry_for(mod(5, "official/zen", version="99.0.0")) is None

    def test_the_first_publisher_of_a_name_keeps_it(self) -> None:
        index = build_index(
            [
                mod(1, "acme/hello", "1.0.0"),
                mod(2, "acme/hello", "9.0.0"),
                mod(3, "bob/other"),
            ]
        )
        assert [(p["id"], p["version"]) for p in index["packages"]] == [
            ("acme/hello", "1.0.0"),
            ("bob/other", "1.0.0"),
        ]

    def test_one_bad_mod_does_not_spoil_the_index(self) -> None:
        index = build_index(
            [mod(1, "acme/hello", blob={"sha256": "x"}), mod(2, "bob/other")]
        )
        parsed = repo_index.parse_index(json.dumps(index).encode())
        assert [p.id for p in parsed.packages] == ["bob/other"]


@pytest.fixture
def modio(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """A fake mod.io serving one real package, ``acme/hello``, in two pages of mods."""
    dist = tmp_path / "dist"
    source = make_source(tmp_path / "src", "acme/hello", "1.2.0")
    build_release([source], dist, name="acme", bundle_libs=False)
    zipped = (dist / "acme-hello.zip").read_bytes()
    info: dict[str, Any] = {
        "zip": zipped,
        "sha": hashlib.sha256(zipped).hexdigest(),
        "seen": [],
    }
    others = [mod(n, f"filler/ext{n}") for n in range(2, 7)]
    hello = mod(1, "acme/hello", "1.2.0", blob={"capabilities": ["log", "storage"]})
    hello["modfile"]["filesize"] = len(zipped)
    hello["modfile"]["metadata_blob"] = json.dumps(
        {
            "synth": 1,
            "id": "acme/hello",
            "version": "1.2.0",
            "sha256": info["sha"],
            "core_api": ">=0.1,<1",
            "capabilities": ["log", "storage"],
        }
    )
    mods = [hello, *others]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            query = parse_qs(url.query)
            info["seen"].append((url.path, query.get("api_key", [""])[0]))
            port = self.server.server_port
            if query.get("api_key", [""])[0] != KEY and not url.path.startswith(
                "/cdn/"
            ):
                return self._json({"error": {"code": 401}}, 401)
            if url.path == f"/v1/games/{MODIO_GAME_ID}/mods":
                limit, offset = int(query["_limit"][0]), int(query["_offset"][0])
                page = mods[
                    offset : offset + min(limit, 3)
                ]  # a short page: it must go on
                return self._json({"data": page, "result_total": len(mods)})
            if url.path == f"/v1/games/{MODIO_GAME_ID}/mods/1/files/10":
                return self._json(
                    {
                        "download": {
                            "binary_url": f"http://localhost:{port}/cdn/hello.zip"
                        }
                    }
                )
            if url.path == "/cdn/hello.zip":
                body = info["zip"]  # read at each request: a test may swap it
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def _json(self, body: dict[str, Any], status: int = 200) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    info["base"] = f"http://127.0.0.1:{server.server_port}/v1"
    try:
        yield info
    finally:
        server.shutdown()
        thread.join(timeout=5)


def wrapper(*members: tuple[str, bytes]) -> bytes:
    """A compressed zip holding these members: what the publisher sends when mod.io's
    firewall refuses the plain package."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members:
            z.writestr(name, data)
    return out.getvalue()


def transport(info: dict[str, Any]) -> ModioTransport:
    return ModioTransport(api_base=info["base"], api_key=KEY, allow_loopback_http=True)


class TestTransport:
    def test_the_listing_is_an_index_read_in_pages(self, modio: dict[str, Any]) -> None:
        raw = transport(modio).read("synth-repo.json", 1_000_000)
        parsed = repo_index.parse_index(raw)
        assert [p.id for p in parsed.packages][0] == "acme/hello"
        assert len(parsed.packages) == 6  # two pages of three
        assert {key for _, key in modio["seen"]} == {KEY}

    def test_there_is_no_signature(self, modio: dict[str, Any]) -> None:
        with pytest.raises(TransportError, match="sign"):
            transport(modio).read("synth-repo.json.sig", 1000)

    def test_a_package_is_downloaded_from_its_fresh_address(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        dest = tmp_path / "got.zip"
        transport(modio).fetch("mod-1-file-10.zip", dest, 10_000_000)
        assert dest.read_bytes() == modio["zip"]

    @pytest.mark.parametrize(
        "name",
        ["../x", "mod-1-file-10.zip/../x", "official-zen.zip", "synth-repo.json"],
    )
    def test_only_a_package_of_the_listing_is_fetched(
        self, modio: dict[str, Any], tmp_path: Path, name: str
    ) -> None:
        with pytest.raises(TransportError):
            transport(modio).fetch(name, tmp_path / "x", 1000)

    def test_a_wrong_key_is_an_error_that_does_not_show_it(
        self, modio: dict[str, Any]
    ) -> None:
        t = ModioTransport(
            api_base=modio["base"], api_key="bad", allow_loopback_http=True
        )
        with pytest.raises(TransportError) as err:
            t.read("synth-repo.json", 1_000_000)
        assert "401" in str(err.value) and "bad" not in str(err.value).replace(
            "mod.io", ""
        )


class TestInstaller:
    def test_the_repository_needs_no_address_and_is_never_trusted(
        self, tmp_path: Path
    ) -> None:
        repo = modio_repository()
        assert (repo.kind, repo.location, repo.trusted, repo.require_signature) == (
            "modio",
            "mod.io",
            False,
            False,
        )
        store = RepoStore(tmp_path / "repositories.json")
        store.add(repo)
        assert store.get("modio") is not None
        with pytest.raises(ConfigError):
            store.add(modio_repository())  # one name, one repository

    def test_guess_kind(self) -> None:
        assert guess_kind("mod.io") == "modio" and guess_kind("modio") == "modio"

    def test_the_default_transport_is_the_games(self, tmp_path: Path) -> None:
        inst = Installer(tmp_path / "rt", core_api_version="0.1.0")
        assert isinstance(inst._default_transport(modio_repository()), ModioTransport)  # noqa: SLF001

    def test_install_asks_first_then_installs_what_the_listing_says(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        inst = Installer(
            tmp_path / "rt",
            core_api_version="0.1.0",
            transport_for=lambda repo: transport(modio),
        )
        inst.repos.add(modio_repository())
        with pytest.raises(UntrustedRepository):
            inst.install("acme/hello")
        assert inst.install("acme/hello", allow_untrusted=True)
        record = inst.state.load().extensions["acme/hello"]
        assert record.version == "1.2.0" and record.repo == "modio"
        assert record.sha256 == modio["sha"]

    def test_a_file_that_is_not_the_listed_one_is_refused(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        original = modio["zip"]
        modio["zip"] = b"X" * len(original)  # same size, other bytes, after the listing
        inst = Installer(
            tmp_path / "rt",
            core_api_version="0.1.0",
            transport_for=lambda repo: transport(modio),
        )
        inst.repos.add(modio_repository())
        with pytest.raises(Exception, match="does not match"):
            inst.install("acme/hello", allow_untrusted=True)


class TestWrappedPackage:
    """The package inside a compressed zip, for when the plain file was refused upstream."""

    def test_the_size_in_the_blob_is_the_packages_not_the_wrappers(self) -> None:
        row = mod(5, "acme/hello", blob={"size": 900})
        row["modfile"]["filesize"] = (
            400  # the wrapper is smaller than the package it holds
        )
        entry = entry_for(row)
        assert entry is not None and entry["size"] == 900

    def test_a_wrapped_package_is_taken_out_and_installs(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        package = modio["zip"]
        modio["zip"] = wrapper(("official-acme-hello.zip", package))
        dest = tmp_path / "got.zip"
        transport(modio).fetch("mod-1-file-10.zip", dest, len(package))
        assert dest.read_bytes() == package
        assert not list(tmp_path.glob("*.part"))

    def test_installing_a_wrapped_package(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        package = modio["zip"]
        modio["zip"] = wrapper(("acme-hello.zip", package))
        inst = Installer(
            tmp_path / "rt",
            core_api_version="0.1.0",
            transport_for=lambda repo: transport(modio),
        )
        inst.repos.add(modio_repository())
        assert inst.install("acme/hello", allow_untrusted=True)
        # the SHA-256 is the package's own, the same as in the release's catalog
        assert (
            inst.state.load().extensions["acme/hello"].sha256
            == hashlib.sha256(package).hexdigest()
        )

    def test_a_wrapper_that_holds_anything_else_is_left_for_the_hash_to_refuse(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        modio["zip"] = wrapper(("a.zip", modio["zip"]), ("readme.txt", b"hi"))
        inst = Installer(
            tmp_path / "rt",
            core_api_version="0.1.0",
            transport_for=lambda repo: transport(modio),
        )
        inst.repos.add(modio_repository())
        with pytest.raises(Exception, match="does not match|larger"):
            inst.install("acme/hello", allow_untrusted=True)

    def test_a_package_that_inflates_past_its_size_is_refused(
        self, modio: dict[str, Any], tmp_path: Path
    ) -> None:
        modio["zip"] = wrapper(("bomb.zip", b"\0" * 5_000_000))
        with pytest.raises(TransportError, match="larger"):
            transport(modio).fetch("mod-1-file-10.zip", tmp_path / "x.zip", 100_000)
        assert not (tmp_path / "x.zip").exists()
