"""The version of an extension is the newest entry of its ``[[changelog]]``."""

from __future__ import annotations

import pytest

from core.extensions.manifest import ManifestError, parse_manifest_text

HEAD = """schema = 1

[extension]
id = "dev/x"
name = "X"
description = "d"
{version}
[compat]
core_api = ">=0.1,<1"

[entry]
module = "ext_main"
"""

CHANGELOG = """
[[changelog]]
version = "0.2.0"
date = "2026-12-01"
notes = ["Reads the weather from a new service.", "Faster start."]

[[changelog]]
version = "0.1.1"
date = "2026-11-20"
notes = ["Fixes a crash."]

[[changelog]]
version = "0.1.0"
date = "2026-11-01"
notes = ["First release."]
"""


def text(*, version: str = "", changelog: str = CHANGELOG) -> str:
    return HEAD.format(version=version) + changelog


def errors(raw: str) -> str:
    with pytest.raises(ManifestError) as info:
        parse_manifest_text(raw)
    return str(info.value)


def test_the_version_is_the_newest_entry_and_the_releases_are_kept() -> None:
    manifest = parse_manifest_text(text())
    assert manifest.version == "0.2.0"
    assert [e.version for e in manifest.changelog] == ["0.2.0", "0.1.1", "0.1.0"]
    newest = manifest.changelog[0]
    assert newest.date == "2026-12-01" and newest.notes[0].startswith(
        "Reads the weather"
    )


def test_a_version_written_next_to_a_changelog_is_refused() -> None:
    message = errors(text(version='version = "0.2.0"\n'))
    assert "extension.version" in message and "newest [[changelog]] entry" in message


def test_a_manifest_with_neither_is_refused_and_says_where_the_version_lives() -> None:
    message = errors(text(changelog=""))
    assert "changelog" in message and "is required" in message


def test_a_manifest_built_before_the_changelog_still_loads_for_what_is_installed() -> (
    None
):
    manifest = parse_manifest_text(text(version='version = "0.1.0"\n', changelog=""))
    assert manifest.version == "0.1.0" and manifest.changelog == ()


@pytest.mark.parametrize(
    ("entry", "expect"),
    [
        ('version = "nope"\ndate = "2026-12-01"\nnotes = ["a"]', "not a valid version"),
        ('version = "1.0.0"\ndate = "1 Dec"\nnotes = ["a"]', "YYYY-MM-DD"),
        ('version = "1.0.0"\ndate = "2026-13-45"\nnotes = ["a"]', "not a date"),
        ('version = "1.0.0"\ndate = "2026-12-01"\nnotes = []', "1 to 30"),
        ('version = "1.0.0"\ndate = "2026-12-01"\nnotes = ["a", ""]', "non-empty"),
        ('version = "1.0.0"\ndate = "2026-12-01"\nnotes = "one line"', "list"),
        ('version = "1.0.0"\ndate = "2026-12-01"', "notes"),
        ('version = "1.0.0"\nnotes = ["a"]', "date"),
        ('version = "1.0.0"\ndate = "2026-12-01"\nnotes = ["a"]\nextra = 1', "extra"),
    ],
)
def test_an_entry_that_is_off_is_named(entry: str, expect: str) -> None:
    assert expect in errors(text(changelog=f"\n[[changelog]]\n{entry}\n"))


def test_the_entries_must_be_newest_first() -> None:
    older_first = """
[[changelog]]
version = "0.1.0"
date = "2026-11-01"
notes = ["a"]

[[changelog]]
version = "0.2.0"
date = "2026-12-01"
notes = ["b"]
"""
    assert "newest first" in errors(text(changelog=older_first))
    twice = older_first.replace("0.2.0", "0.1.0")
    assert "newest first" in errors(text(changelog=twice))


def test_a_note_cannot_be_a_wall_of_text() -> None:
    long_note = "x" * 401
    assert "longer than 400" in errors(
        text(
            changelog=f'\n[[changelog]]\nversion = "1.0.0"\ndate = "2026-12-01"\nnotes = ["{long_note}"]\n'
        )
    )


class TestWhatIsNewInTheCatalog:
    """The rows the WebUI draws carry the newest releases' notes."""

    def test_a_row_carries_the_changelog_of_the_catalog_then_of_the_installed_copy(
        self, tmp_path
    ) -> None:
        from tests.test_extensions_repo import Repo, add_repo, installer

        repo = Repo(tmp_path / "repo", tmp_path)
        repo.add("dev/x", "1.0.0")
        repo.publish()
        inst = installer(tmp_path)
        add_repo(inst, repo)
        (row,) = inst.rows()[0]
        assert row.changelog == [
            {"version": "1.0.0", "date": "2026-01-01", "notes": ["test build"]}
        ]
        inst.install("dev/x")
        # The repository goes away: what is installed still says what it is.
        inst.repos.remove("test")
        (row,) = inst.rows()[0]
        assert row.installed == "1.0.0" and row.changelog[0]["version"] == "1.0.0"
