"""Download the default skins (Rei, Zero) from the official repository into a folder.

Run by the Dockerfile at build time: the image carries the skins published by the
official plugins repository (``official/skin_rei``, ``official/skin_zero``), not a copy
kept in this repository. The packages are fetched through the same installer the running
Core uses, so the catalog signature and every SHA-256 are checked, and each skin lands
with the ``.synth-extension`` marker of the extension it came from.

    python scripts/fetch_default_skins.py --out /app/.skins-seed

``--repo-dir`` reads an unsigned local repository instead (tests, offline builds). The
build fails when a skin cannot be fetched: an image without them would have no Rei, which
every other skin's animations fall back to.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

#: The default skins and the extensions that publish them.
DEFAULT_SKIN_EXTENSIONS = ("official/skin_rei", "official/skin_zero")


def fetch(
    out: Path, extension_ids: tuple[str, ...], repo_dir: Path | None
) -> list[str]:
    """Install ``extension_ids`` into a scratch runtime and leave their skins in ``out``."""
    from core.extensions.repo.config import Repository
    from core.extensions.repo.installer import Installer
    from core.extensions.repo.transports import (
        GithubReleaseTransport,
        LocalTransport,
        Transport,
    )

    def transport_for(repo: Repository) -> Transport:
        # The Core reads the GitHub token from its database; a build has none, only the
        # environment (a token only raises GitHub's download limit).
        if repo.kind == "github":
            return GithubReleaseTransport(
                repo.location.removeprefix("github:"),
                repo.branch or "latest",
                token=os.environ.get("GITHUB_TOKEN") or None,
            )
        return LocalTransport(Path(repo.location))

    with tempfile.TemporaryDirectory(prefix="fetch-skins-") as scratch:
        installer = Installer(Path(scratch), skins_dir=out, transport_for=transport_for)
        if repo_dir is not None:
            # The official repository is always there (built in); a local one is added.
            installer.repos.add(
                Repository(
                    name="seed",
                    location=str(repo_dir),
                    kind="local",
                    require_signature=False,
                    trusted=True,
                    priority=0,
                )
            )
        installed: list[str] = []
        for ext_id in extension_ids:
            installer.install(ext_id, allow_untrusted=True)
            installed.append(ext_id)
        notes = installer.sync_skins()
    if notes:
        raise RuntimeError("; ".join(notes))
    return installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repo-dir", type=Path, default=None)
    parser.add_argument("ids", nargs="*", default=list(DEFAULT_SKIN_EXTENSIONS))
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        installed = fetch(args.out, tuple(args.ids), args.repo_dir)
    except Exception as exc:  # noqa: BLE001 - any failure must fail the build
        print(f"fetch_default_skins: {exc}", file=sys.stderr)
        return 1
    for ext_id in installed:
        print(f"fetch_default_skins: {ext_id}")
    missing = [
        p.name
        for p in (args.out / "Rei", args.out / "Zero")
        if not (p / "model.vrm").is_file()
    ]
    if missing:
        print(f"fetch_default_skins: no model for {missing}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
