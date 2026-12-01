"""The repository the Core adds at the first start (Scarlet-Raine's), and the extensions that
moved to it from the official one."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.extensions.repo import config
from core.extensions.repo.config import RAINE_NAME, Repository
from core.extensions.repo.installer import Installer
from tests.test_extensions_repo import Repo, add_repo


def installer(tmp_path: Path) -> Installer:
    return Installer(tmp_path / "runtime", core_api_version="0.1.0")


def provision(monkeypatch: pytest.MonkeyPatch, *repos: Repository) -> None:
    monkeypatch.setattr(
        "core.extensions.repo.installer.provisioned_repositories", lambda: list(repos)
    )


def stand_in(tmp_path: Path) -> tuple[Repo, Repository]:
    bundle = Repo(tmp_path / "raine", tmp_path)
    bundle.sign_with_new_key()
    repo = Repository(
        name=RAINE_NAME,
        location=str(bundle.dir),
        kind="local",
        public_key=bundle.public,
        require_signature=True,
        trusted=True,
    )
    return bundle, repo


class TestTheRepositoryIsPinned:
    def test_it_is_signed_trusted_not_builtin_and_follows_the_official_channel(
        self,
    ) -> None:
        repo = config.raine_repository()
        assert (repo.name, repo.kind, repo.builtin) == (RAINE_NAME, "github", False)
        assert repo.require_signature and repo.trusted
        assert repo.location.endswith("synthetic-heart-raine-plugins")
        assert repo.public_key == config.RAINE_KEY
        # a bare public key is 32 bytes of base64, and not the official repository's
        import base64

        assert len(base64.b64decode(repo.public_key)) == 32
        assert repo.public_key != config.OFFICIAL_KEY

    def test_the_real_list_names_it(self) -> None:
        assert [r.name for r in config.provisioned_repositories()] == [RAINE_NAME]


class TestSeeding:
    def test_it_is_added_once_and_a_removal_sticks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, repo = stand_in(tmp_path)
        provision(monkeypatch, repo)
        inst = installer(tmp_path)
        assert inst.provision_repositories() == [RAINE_NAME]
        assert inst.repos.get(RAINE_NAME) is not None
        assert inst.provision_repositories() == []  # nothing twice
        assert inst.repos.remove(RAINE_NAME) is True  # it is removable
        assert installer(tmp_path).provision_repositories() == []  # and stays removed
        assert inst.repos.get(RAINE_NAME) is None

    def test_one_the_operator_already_added_is_not_replaced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, repo = stand_in(tmp_path)
        provision(monkeypatch, repo)
        inst = installer(tmp_path)
        mine = Repository(name=RAINE_NAME, location="/somewhere/else", kind="local")
        inst.repos.add(mine)
        assert inst.provision_repositories() == []
        found = inst.repos.get(RAINE_NAME)
        assert found is not None and found.location == "/somewhere/else"

    def test_what_it_offers_as_a_default_installs_on_a_first_start_and_is_granted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle, repo = stand_in(tmp_path)
        bundle.add("scarlet-raine/synth_stage")
        bundle.add("scarlet-raine/extra")
        bundle.publish(name=RAINE_NAME, defaults=("scarlet-raine/synth_stage",))
        provision(monkeypatch, repo)
        inst = installer(tmp_path)
        installed, failed = inst.ensure_defaults()
        assert installed == ["scarlet-raine/synth_stage"] and failed == []
        assert inst.grants.granted(
            "scarlet-raine/synth_stage"
        )  # granted what it declares
        assert set(inst.state.load().extensions) == {"scarlet-raine/synth_stage"}

    def test_an_unreadable_repository_keeps_the_defaults_for_the_next_start(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, repo = stand_in(tmp_path)  # nothing published: no index to read
        provision(monkeypatch, repo)
        inst = installer(tmp_path)
        _, failed = inst.ensure_defaults()
        assert failed and not inst.state.load().defaults_done


class TestAnExtensionThatChangedPublisher:
    OLD, NEW = "official/synth_stage", "scarlet-raine/synth_stage"

    def installed_as_official(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Installer:
        official = Repo(tmp_path / "official", tmp_path)
        official.add(self.OLD)
        official.publish(name="test")
        inst = installer(tmp_path)
        add_repo(inst, official)
        inst.install(self.OLD)
        inst.grant(self.OLD)
        (inst.data_dir(self.OLD)).mkdir(parents=True)
        (inst.data_dir(self.OLD) / "note.txt").write_text("kept")
        monkeypatch.setattr(
            "core.extensions.repo.installer.RENAMED_EXTENSIONS", {self.OLD: self.NEW}
        )
        return inst

    def test_files_data_grants_and_record_follow_the_new_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inst = self.installed_as_official(tmp_path, monkeypatch)
        before = inst.grants.granted(self.OLD)
        assert before
        assert inst.migrate_renamed() == [self.NEW]
        state = inst.state.load()
        assert self.OLD not in state.extensions and self.NEW in state.extensions
        assert state.extensions[self.NEW].repo == RAINE_NAME  # updates come from there
        assert (inst.install_dir(self.NEW) / "synth-extension.toml").is_file()
        assert not inst.install_dir(self.OLD).exists()
        assert (inst.data_dir(self.NEW) / "note.txt").read_text() == "kept"
        assert inst.grants.granted(self.NEW) == before
        assert inst.grants.granted(self.OLD) == frozenset()

    def test_it_runs_once_and_ignores_what_is_not_installed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inst = self.installed_as_official(tmp_path, monkeypatch)
        assert inst.migrate_renamed() == [self.NEW]
        assert inst.migrate_renamed() == []
        fresh = installer(tmp_path / "other")
        assert fresh.migrate_renamed() == []

    def test_a_new_id_that_is_already_installed_is_left_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inst = self.installed_as_official(tmp_path, monkeypatch)
        state = inst.state.load()
        state.extensions[self.NEW] = state.extensions[self.OLD]
        inst.state.save(state)
        assert inst.migrate_renamed() == []
        assert self.OLD in inst.state.load().extensions

    def test_the_real_map_names_both_of_her_extensions(self) -> None:
        assert config.RENAMED_EXTENSIONS == {
            "official/synth_stage": "scarlet-raine/synth_stage",
            "official/synth_dashboard": "scarlet-raine/synth_dashboard",
        }
