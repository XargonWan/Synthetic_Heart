"""The Docker build downloads Rei and Zero from a repository into the image's seed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from core.extensions.repo.pack import build_index, pack_extension
from core.extensions.skins import read_marker
from tests.test_extension_skins import make_renderer_source, make_skin_source

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "fetch_default_skins.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("fetch_default_skins", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _repo(tmp_path: Path, *skins: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for skin in skins:
        src = make_skin_source(
            tmp_path / "s", ext_id=f"dev/skin_{skin.lower()}", skin=skin
        )
        pack_extension(src, repo, bundle_libs=False)
    pack_extension(make_renderer_source(tmp_path / "s"), repo, bundle_libs=False)
    build_index(repo, name="test")
    return repo


def test_the_default_skins_are_fetched_with_the_marker_of_their_extension(
    tmp_path: Path,
) -> None:
    script = _load_script()
    out = tmp_path / "seed"
    repo = _repo(tmp_path, "Rei", "Zero")
    code = script.main(
        ["--out", str(out), "--repo-dir", str(repo), "dev/skin_rei", "dev/skin_zero"]
    )
    assert code == 0
    for skin in ("Rei", "Zero"):
        assert (out / skin / "model.vrm").is_file()
        assert read_marker(out / skin)["id"] == f"dev/skin_{skin.lower()}"  # type: ignore[index]


def test_the_build_fails_when_a_default_skin_cannot_be_fetched(tmp_path: Path) -> None:
    script = _load_script()
    repo = _repo(tmp_path, "Rei")  # Zero is not published
    code = script.main(
        [
            "--out",
            str(tmp_path / "seed"),
            "--repo-dir",
            str(repo),
            "dev/skin_rei",
            "dev/skin_zero",
        ]
    )
    assert code == 1
