"""The rule that a version is bumped with every change, enforced when a release is built.

An extension's version is the newest entry of its ``[[changelog]]``. An installation updates an
extension when the catalog offers a **higher** version; a change that keeps the version never
reaches anybody who has it installed. So before a rolling release replaces the one that is live,
``check_release`` compares what was built with what is live:

* the version must have a changelog entry (the packer already insists on it);
* the same version live with **other content** (``source_sha256``, what the author wrote, with
  the libraries left out: see :func:`core.extensions.archive.archive_source_sha256`) is an error:
  add a changelog entry with a higher version;
* a version **lower** than the live one is an error (it would never be offered).

When the live catalog predates ``source_sha256`` there is nothing to compare, and that is said as
a note, not an error. A first release (nothing live) has nothing to compare either.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from packaging.version import InvalidVersion, Version

from core.extensions.repo.index import IndexError_, PackageEntry, RepoIndex, parse_index


@dataclass(frozen=True)
class Finding:
    """One thing the check has to say. ``error`` stops the release; a ``note`` does not."""

    extension_id: str
    message: str
    error: bool = True


def check_release(built: RepoIndex, live: RepoIndex | None) -> list[Finding]:
    """What is wrong (or unknown) about the packages in ``built`` against the ``live`` catalog."""
    findings: list[Finding] = []
    live_by_id: dict[str, PackageEntry] = {}
    for entry in live.packages if live is not None else ():
        best = live_by_id.get(entry.id)
        if best is None or entry.parsed_version > best.parsed_version:
            live_by_id[entry.id] = entry
    for entry in built.packages:
        if not entry.changelog or entry.changelog[0].version != entry.version:
            findings.append(
                Finding(
                    entry.id,
                    f"{entry.version} has no changelog entry: the newest [[changelog]] entry "
                    "of the manifest is the version",
                )
            )
        old = live_by_id.get(entry.id)
        if old is None:
            continue
        try:
            newer = Version(entry.version) > Version(old.version)
            same = Version(entry.version) == Version(old.version)
        except InvalidVersion:
            continue
        if same:
            if not old.source_sha256:
                findings.append(
                    Finding(
                        entry.id,
                        f"{entry.version} is live without a source hash: cannot tell whether "
                        "it changed (the next build will carry one)",
                        error=False,
                    )
                )
            elif old.source_sha256 != entry.source_sha256:
                findings.append(
                    Finding(
                        entry.id,
                        f"{entry.version} is live with other content: add a [[changelog]] "
                        "entry with a higher version for the change",
                    )
                )
        elif not newer:
            findings.append(
                Finding(
                    entry.id,
                    f"{entry.version} is lower than the live {old.version}: it would never be "
                    "offered",
                )
            )
    return findings


def load_live(
    source: str, fetch: Callable[[str], bytes] | None = None
) -> RepoIndex | None:
    """The live catalog from a file or an ``https://`` URL, or ``None`` when there is none yet
    (no such file; the URL answers 404: a first release)."""
    if source.startswith("http://"):
        raise ValueError("the live catalog is read over https, not http")
    if source.startswith("https://"):
        read = fetch or _fetch
        try:
            raw = read(source)
        except FileNotFoundError:
            return None
    else:
        path = Path(source)
        if not path.is_file():
            return None
        raw = path.read_bytes()
    try:
        return parse_index(raw)
    except IndexError_ as exc:
        raise ValueError(
            f"the live catalog is not readable: {'; '.join(exc.problems)}"
        ) from exc


def _fetch(url: str) -> bytes:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=30) as reply:  # noqa: S310 - https, checked above
            return reply.read(16 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FileNotFoundError(url) from exc
        raise


def report(findings: list[Finding]) -> str:
    lines = [
        f"{'ERROR' if f.error else 'note'}: {f.extension_id} {f.message}"
        for f in findings
    ]
    return "\n".join(lines)


def built_index(dist: Path) -> RepoIndex:
    return parse_index((dist / "synth-repo.json").read_bytes())
