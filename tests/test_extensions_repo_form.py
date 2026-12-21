"""Adding a repository: a GitHub repository's "branch" is a release tag, and every place says so."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.extensions.cli import build_parser
from core.extensions.repo.transports import GithubReleaseTransport, TransportError
from tests.test_extensions_store import post, store  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent


def test_the_form_calls_it_a_release_tag_for_a_github_address_and_a_branch_for_git() -> (
    None
):
    script = (ROOT / "res/synth_webui/js/extension_store.js").read_text(
        encoding="utf-8"
    )
    form = script[
        script.index("function repoForm") : script.index("function repoTable")
    ]
    # the label and the placeholder follow what is typed in the address
    assert "startsWith('github:')" in form
    assert "'Release tag'" in form and "'Branch'" in form
    assert "latest-develop" in form
    assert "location.addEventListener('input'" in form
    assert "branch (Git only)" not in script  # the old label that hid the tag


def test_the_command_line_takes_tag_as_well_as_branch() -> None:
    parser = build_parser()
    args = parser.parse_args(
        ["repo", "add", "x", "github:o/r", "--tag", "latest-develop"]
    )
    assert args.branch == "latest-develop"
    args = parser.parse_args(["repo", "add", "x", "github:o/r", "--branch", "latest"])
    assert args.branch == "latest"


def test_a_404_names_the_tag_and_says_where_to_change_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = GithubReleaseTransport("owner/repo")  # no tag given: "latest"

    def missing(*_: Any, **__: Any) -> Any:
        raise TransportError("download failed: HTTP 404")

    monkeypatch.setattr(
        "core.extensions.repo.transports._https_stream", missing, raising=True
    )
    with pytest.raises(TransportError) as info:
        transport.read("synth-repo.json", 100)
    text = str(info.value)
    assert "'latest'" in text and "latest-develop" in text and "Release tag" in text


@pytest.mark.asyncio
async def test_the_api_takes_tag_for_a_repository_that_names_it_so(
    store: dict[str, Any],
) -> None:  # noqa: F811
    inst, repo = store["inst"], store["repo"]
    reply = await post(
        store,
        "repo/add",
        {
            "name": "tagged",
            "kind": "local",
            "location": str(repo.dir),
            "key": repo.public,
            "tag": "latest-develop",
        },
    )
    assert reply["ok"] is True
    added = inst.repos.get("tagged")
    assert added is not None and added.branch == "latest-develop"


GITHUB_FORMS = [
    "github:XargonWan/synthetic-heart-raine-plugins",
    "https://github.com/XargonWan/synthetic-heart-raine-plugins",
    "https://github.com/XargonWan/synthetic-heart-raine-plugins/",
    "https://github.com/XargonWan/synthetic-heart-raine-plugins.git",
    "http://www.github.com/XargonWan/synthetic-heart-raine-plugins",
    "git@github.com:XargonWan/synthetic-heart-raine-plugins.git",
    "ssh://git@github.com/XargonWan/synthetic-heart-raine-plugins.git",
]


@pytest.mark.parametrize("written", GITHUB_FORMS)
def test_every_way_of_writing_a_github_repository_means_its_releases(
    written: str,
) -> None:
    from core.extensions.repo.transports import github_shorthand, guess_kind

    assert github_shorthand(written) == "github:XargonWan/synthetic-heart-raine-plugins"
    # the catalog is a release asset, not a file of the repository
    assert guess_kind(written) == "github"


@pytest.mark.parametrize(
    "other",
    [
        "https://gitlab.com/o/r.git",
        "https://example.com/catalog",
        "https://github.com/o",  # an owner, not a repository
        "https://github.com/o/r/tree/main",  # a page of one
        "/home/me/ext",
        "git@gitlab.com:o/r.git",
    ],
)
def test_anything_else_keeps_its_own_kind(other: str) -> None:
    from core.extensions.repo.transports import github_shorthand, guess_kind

    assert github_shorthand(other) is None
    assert guess_kind(other) != "github"


@pytest.mark.asyncio
async def test_the_form_stores_a_github_address_as_a_release_repository(
    store: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    inst = store["inst"]
    monkeypatch.setattr(
        inst,
        "load_index",
        lambda repo, refresh=False: (SimpleNamespace(packages=[]), False),
    )
    reply = await post(
        store,
        "repo/add",
        {
            "name": "raine",
            "location": "https://github.com/XargonWan/synthetic-heart-raine-plugins",
            "tag": "latest-develop",
        },
    )
    assert reply["ok"] is True
    added = inst.repos.get("raine")
    assert added is not None
    assert (added.kind, added.location, added.branch) == (
        "github",
        "github:XargonWan/synthetic-heart-raine-plugins",
        "latest-develop",
    )


def test_the_command_line_stores_it_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.extensions import cli
    from core.extensions.repo.installer import Installer
    from types import SimpleNamespace

    monkeypatch.setattr(
        Installer,
        "load_index",
        lambda self, repo, refresh=False: (SimpleNamespace(packages=[]), False),
    )
    lines: list[str] = []
    code = cli.run(
        [
            "--root",
            str(tmp_path / "runtime"),
            "repo",
            "add",
            "raine",
            "https://github.com/XargonWan/synthetic-heart-raine-plugins.git",
            "--tag",
            "latest-develop",
        ],
        lines.append,
    )
    assert code == 0, lines
    repo = Installer(tmp_path / "runtime").repos.get("raine")
    assert repo is not None
    assert (repo.kind, repo.location, repo.branch) == (
        "github",
        "github:XargonWan/synthetic-heart-raine-plugins",
        "latest-develop",
    )
