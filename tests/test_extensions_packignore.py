"""An extension keeps the sources that build its files next to them, and ``.packignore`` keeps
them out of the package."""

from __future__ import annotations

import zipfile
from pathlib import Path

from core.extensions.repo.pack import pack_extension, packignore
from tests.test_extensions_repo import make_source


def names_in(archive: Path) -> set[str]:
    with zipfile.ZipFile(archive) as bundle:
        return set(bundle.namelist())


def source_with_client(tmp_path: Path) -> Path:
    src = make_source(tmp_path, "dev/stage")
    (src / "client" / "src").mkdir(parents=True)
    (src / "client" / "src" / "App.vue").write_text("<template/>")
    (src / "client" / "node_modules" / "x").mkdir(parents=True)
    (src / "client" / "node_modules" / "x" / "i.js").write_text("1")
    (src / "web").mkdir()
    (src / "web" / "index.html").write_text("<html/>")
    (src / "build.sh").write_text("#!/bin/sh\n")
    (src / "docs").mkdir()
    (src / "docs" / "keep.md").write_text("k")
    return src


def test_what_is_listed_is_not_packed_and_the_rest_is(tmp_path: Path) -> None:
    src = source_with_client(tmp_path)
    (src / ".packignore").write_text("# the client builds web/\nclient/\nbuild.sh\n\n")
    archive, _ = pack_extension(src, tmp_path / "repo", bundle_libs=False)
    found = names_in(archive)
    assert {"web/index.html", "docs/keep.md", "ext_main.py"} <= found
    assert not any(n.startswith("client/") for n in found)
    assert "build.sh" not in found and ".packignore" not in found


def test_without_the_file_everything_but_node_modules_is_packed(tmp_path: Path) -> None:
    src = source_with_client(tmp_path)
    archive, _ = pack_extension(src, tmp_path / "repo", bundle_libs=False)
    found = names_in(archive)
    assert "client/src/App.vue" in found and "build.sh" in found
    assert not any("node_modules" in n for n in found)  # never


def test_a_nested_path_is_matched_whole_not_by_its_last_name(tmp_path: Path) -> None:
    src = source_with_client(tmp_path)
    (src / "docs" / "client").mkdir()
    (src / "docs" / "client" / "kept.md").write_text("k")
    (src / ".packignore").write_text("client\n")
    archive, _ = pack_extension(src, tmp_path / "repo", bundle_libs=False)
    found = names_in(archive)
    assert "docs/client/kept.md" in found  # only the top-level client is listed
    assert "client/src/App.vue" not in found


def test_the_file_is_read_as_paths_without_comments(tmp_path: Path) -> None:
    src = tmp_path / "e"
    src.mkdir()
    (src / ".packignore").write_text("  # c\n/a/\n\nb/c\n")
    assert packignore(src) == {"a", "b/c"}
    assert packignore(tmp_path / "none") == set()


def test_tool_caches_are_never_packed(tmp_path: Path) -> None:
    src = make_source(tmp_path, "dev/cached")
    for cache in (".ruff_cache", ".mypy_cache", ".pytest_cache"):
        (src / cache).mkdir()
        (src / cache / "x").write_text("1")
    archive, _ = pack_extension(src, tmp_path / "repo", bundle_libs=False)
    assert not any("_cache" in n for n in names_in(archive))
