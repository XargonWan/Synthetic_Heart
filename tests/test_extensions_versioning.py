"""A version is bumped with every change: the source hash, the index fields, the check that stops a
release that changes a live version, and the packer that refuses a manifest without a changelog."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest

from core.extensions import cli
from core.extensions.archive import archive_source_sha256
from core.extensions.repo import index as repo_index
from core.extensions.repo import versioning
from core.extensions.repo.pack import PackError, build_index, pack_extension
from tests.test_extensions_repo import Repo, make_source


def built(tmp_path: Path, name: str, ext_id: str, version: str, **files: bytes):
    repo = Repo(tmp_path / name, tmp_path)
    repo.add(ext_id, version, extra_files=files or None)
    repo.publish()
    return repo.dir


def index_of(directory: Path) -> repo_index.RepoIndex:
    return repo_index.parse_index((directory / "synth-repo.json").read_bytes())


# ------------------------------------------------------------------ the source hash


def test_the_source_hash_ignores_the_libraries_and_the_order(tmp_path: Path) -> None:
    src = make_source(tmp_path / "s", "dev/x")
    first, _ = pack_extension(src, tmp_path / "a", bundle_libs=False)
    # the same source, and a library that resolved to something else in between
    lib = src / "lib"
    lib.mkdir()
    (lib / "dep.py").write_text("VERSION = 2")
    second, _ = pack_extension(src, tmp_path / "b", bundle_libs=False)
    assert first.read_bytes() != second.read_bytes()  # the whole file differs ...
    assert archive_source_sha256(first) == archive_source_sha256(
        second
    )  # ... what was written does not


def test_the_source_hash_moves_with_any_file_the_author_wrote(tmp_path: Path) -> None:
    one = pack_extension(
        make_source(tmp_path / "1", "dev/x"), tmp_path / "a", bundle_libs=False
    )[0]
    code = make_source(tmp_path / "2", "dev/x", extra_files={"ext_main2.py": b"x = 1"})
    two = pack_extension(code, tmp_path / "b", bundle_libs=False)[0]
    assert archive_source_sha256(one) != archive_source_sha256(two)
    # a renamed file is a change too, not only its bytes
    with zipfile.ZipFile(two) as z:
        assert "ext_main2.py" in z.namelist()


# --------------------------------------------------------------------- the packer


def test_a_manifest_without_a_changelog_is_not_packed(tmp_path: Path) -> None:
    src = make_source(tmp_path / "s", "dev/x")
    text = (src / "synth-extension.toml").read_text()
    old_form = re.sub(r"\[\[changelog\]\].*?\n\n", "", text, count=1, flags=re.S)
    old_form = old_form.replace("[extension]\n", '[extension]\nversion = "1.0.0"\n', 1)
    assert "[[changelog]]" not in old_form
    (src / "synth-extension.toml").write_text(old_form)
    with pytest.raises(PackError, match="no .*changelog"):
        pack_extension(src, tmp_path / "out", bundle_libs=False)


def test_the_index_carries_the_source_hash_and_the_newest_releases(
    tmp_path: Path,
) -> None:
    (entry,) = index_of(built(tmp_path, "r", "dev/x", "1.0.0")).packages
    assert len(entry.source_sha256) == 64
    assert [r.version for r in entry.changelog] == ["1.0.0"]
    assert entry.changelog[0].notes == ("test build",)


# ------------------------------------------------------------------ the release check


def test_the_same_version_with_other_content_is_an_error(tmp_path: Path) -> None:
    live = index_of(built(tmp_path, "live", "dev/x", "1.0.0"))
    changed = index_of(built(tmp_path, "new", "dev/x", "1.0.0", **{"more.py": b"1"}))
    findings = versioning.check_release(changed, live)
    assert [f.error for f in findings] == [True]
    assert (
        "other content" in findings[0].message
        and "higher version" in findings[0].message
    )


def test_the_same_content_is_fine_and_a_new_version_is_fine(tmp_path: Path) -> None:
    live = index_of(built(tmp_path, "live", "dev/x", "1.0.0"))
    assert (
        versioning.check_release(
            index_of(built(tmp_path, "same", "dev/x", "1.0.0")), live
        )
        == []
    )
    bumped = index_of(built(tmp_path, "bump", "dev/x", "1.0.1", **{"more.py": b"1"}))
    assert versioning.check_release(bumped, live) == []


def test_a_version_that_went_backwards_is_an_error(tmp_path: Path) -> None:
    live = index_of(built(tmp_path, "live", "dev/x", "1.1.0"))
    older = index_of(built(tmp_path, "old", "dev/x", "1.0.0", **{"more.py": b"1"}))
    (finding,) = versioning.check_release(older, live)
    assert finding.error and "lower than the live 1.1.0" in finding.message


def test_a_new_extension_and_a_first_release_have_nothing_to_compare(
    tmp_path: Path,
) -> None:
    mine = index_of(built(tmp_path, "mine", "dev/x", "1.0.0"))
    assert versioning.check_release(mine, None) == []
    other = index_of(built(tmp_path, "other", "dev/y", "1.0.0"))
    assert versioning.check_release(mine, other) == []


def test_a_live_catalog_from_before_the_hash_is_a_note_not_an_error(
    tmp_path: Path,
) -> None:
    import dataclasses

    live = index_of(built(tmp_path, "live", "dev/x", "1.0.0"))
    old = dataclasses.replace(
        live,
        packages=tuple(dataclasses.replace(p, source_sha256="") for p in live.packages),
    )
    (finding,) = versioning.check_release(
        index_of(built(tmp_path, "n", "dev/x", "1.0.0")), old
    )
    assert finding.error is False and "cannot tell" in finding.message


def test_the_live_catalog_is_read_from_a_file_a_url_or_nothing(tmp_path: Path) -> None:
    directory = built(tmp_path, "live", "dev/x", "1.0.0")
    assert versioning.load_live(str(directory / "synth-repo.json")) is not None
    assert versioning.load_live(str(tmp_path / "missing.json")) is None
    raw = (directory / "synth-repo.json").read_bytes()
    assert (
        versioning.load_live("https://example.test/synth-repo.json", lambda url: raw)
        is not None
    )

    def gone(url: str) -> bytes:
        raise FileNotFoundError(url)

    assert versioning.load_live("https://example.test/synth-repo.json", gone) is None
    with pytest.raises(ValueError, match="https"):
        versioning.load_live("http://example.test/synth-repo.json")


def test_the_command_fails_the_release_that_changes_a_live_version(
    tmp_path: Path,
) -> None:
    live = built(tmp_path, "live", "dev/x", "1.0.0")
    changed = built(tmp_path, "new", "dev/x", "1.0.0", **{"more.py": b"1"})
    lines: list[str] = []
    code = cli.run(
        ["check-release", str(changed), "--against", str(live / "synth-repo.json")],
        lines.append,
    )
    assert (
        code == 1
        and "other content" in "\n".join(lines)
        and "not released" in "\n".join(lines)
    )
    lines.clear()
    assert (
        cli.run(
            ["check-release", str(changed), "--against", str(tmp_path / "none.json")],
            lines.append,
        )
        == 0
    )
    assert "nothing live" in lines[-1]
    assert build_index  # (the index is what the command reads)
