"""Tests for core.outbound_file_utils (outbound attachment path safety + MIME)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core import outbound_file_utils as ofu


@pytest.fixture()
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the allowed roots at an isolated temp directory."""
    root = tmp_path / "sandbox"
    root.mkdir()
    monkeypatch.setenv("AGENT_FS_ROOTS", str(root))
    return root


def test_allowed_file_roots_from_env(sandbox: Path) -> None:
    roots = ofu.allowed_file_roots()
    assert sandbox.resolve() in roots


def test_agent_fs_roots_keeps_windows_drive_letters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``C:/a:D:/b`` is two roots, not four fragments split on the drive colon."""
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    root_a.mkdir()
    root_b.mkdir()
    monkeypatch.setenv("AGENT_FS_ROOTS", f"{root_a}:{root_b}")

    roots = ofu.allowed_file_roots()
    assert root_a.resolve() in roots
    assert root_b.resolve() in roots

    f = root_b / "note.txt"
    f.write_text("hi")
    resolved, err = ofu.resolve_safe_outbound_path(str(f))
    assert err is None
    assert resolved == f.resolve()


def test_allowed_file_roots_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_FS_ROOTS", raising=False)
    monkeypatch.setenv("AGENT_FS_ROOT", "/app")
    monkeypatch.setenv("SYNTH_LOG_DIR", "/app/logs")
    roots = ofu.allowed_file_roots()
    assert Path("/app").resolve() in roots
    assert Path("/app/logs").resolve() in roots


def test_allowed_file_roots_default_to_the_app_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no override the sandbox root is the application tree, not "/app".

    In the container the app lives at /app, so the two are the same directory and
    nothing changes. In a bare checkout "/app" does not exist and every outbound
    attachment was rejected with "Path is outside allowed roots" — the text still
    arrived, the media was silently dropped (broke every voice note on Telegram
    from a Windows dev tree).
    """
    monkeypatch.delenv("AGENT_FS_ROOTS", raising=False)
    monkeypatch.delenv("AGENT_FS_ROOT", raising=False)
    monkeypatch.delenv("SYNTH_LOG_DIR", raising=False)

    app_root = Path(ofu.__file__).resolve().parent.parent
    roots = ofu.allowed_file_roots()
    assert app_root in roots
    assert (app_root / "logs") in roots

    # An ordinary file inside the app tree must be deliverable.
    resolved, err = ofu.resolve_safe_outbound_path(str(Path(ofu.__file__).resolve()))
    assert err is None
    assert resolved is not None


def test_resolve_safe_outbound_path_absolute_inside(sandbox: Path) -> None:
    f = sandbox / "doc.txt"
    f.write_text("hello")
    resolved, err = ofu.resolve_safe_outbound_path(str(f))
    assert err is None
    assert resolved == f.resolve()


def test_resolve_safe_outbound_path_relative(sandbox: Path) -> None:
    f = sandbox / "rel.txt"
    f.write_text("hi")
    resolved, err = ofu.resolve_safe_outbound_path("rel.txt")
    assert err is None
    assert resolved == f.resolve()


def test_resolve_safe_outbound_path_empty() -> None:
    resolved, err = ofu.resolve_safe_outbound_path("")
    assert resolved is None
    assert err == "Missing path"


def test_resolve_safe_outbound_path_traversal_blocked(sandbox: Path) -> None:
    # A ../ escape attempt must be rejected even if the target exists.
    outside = sandbox.parent / "secret.txt"
    outside.write_text("nope")
    resolved, err = ofu.resolve_safe_outbound_path(str(sandbox / ".." / "secret.txt"))
    assert resolved is None
    assert err == "Path is outside allowed roots"


def test_resolve_safe_outbound_path_missing_file(sandbox: Path) -> None:
    resolved, err = ofu.resolve_safe_outbound_path(str(sandbox / "nope.txt"))
    assert resolved is None
    assert err == "File does not exist"


def test_resolve_safe_outbound_path_directory_rejected(sandbox: Path) -> None:
    d = sandbox / "subdir"
    d.mkdir()
    resolved, err = ofu.resolve_safe_outbound_path(str(d))
    assert resolved is None
    assert err == "Path is not a regular file"


def test_app_generated_clip_outside_the_roots_is_deliverable(
    sandbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The container keeps Vox's output on a volume outside the app tree.

    `docker-compose.yml` sets ``VOX_OUTPUT_DIR=/config/media/tts`` (a mounted
    volume, so clips survive a rebuild), which is outside the ``/app`` sandbox.
    Without this exemption the clip is synthesised, plays on the avatar, and is
    then refused by the outbound path check.
    """
    clips = tmp_path / "config_media_tts"
    clips.mkdir()
    monkeypatch.setenv("VOX_OUTPUT_DIR", str(clips))

    clip = clips / "vox_1789849965.wav"
    clip.write_bytes(b"RIFF" + b"\x00" * 36)
    resolved, err = ofu.resolve_safe_outbound_path(str(clip))
    assert err is None
    assert resolved == clip.resolve()

    # A streamed reply's chunk carries the same prefix and is equally deliverable.
    chunk = clips / "vox_171_3.wav"
    chunk.write_bytes(b"RIFF" + b"\x00" * 36)
    assert ofu.resolve_safe_outbound_path(str(chunk))[1] is None


def test_the_converted_voice_clip_is_the_producers_file_too(
    sandbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat that takes ogg/mp3/m4a gets the clip converted next to the wav: refusing it
    dropped the voice message on Telegram while the WebUI played it."""
    clips = tmp_path / "config_media_tts"
    clips.mkdir()
    monkeypatch.setenv("VOX_OUTPUT_DIR", str(clips))
    for name in ("vox_1796661145.ogg", "vox_1.mp3", "vox_2.m4a"):
        clip = clips / name
        clip.write_bytes(b"\x00" * 16)
        assert ofu.resolve_safe_outbound_path(str(clip))[1] is None, name
    stray = clips / "other.ogg"
    stray.write_bytes(b"\x00" * 16)
    assert (
        ofu.resolve_safe_outbound_path(str(stray))[1] == "Path is outside allowed roots"
    )


def test_app_generated_media_exemption_is_not_a_free_pass(
    sandbox: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the configured directory AND the producer's own name qualify."""
    clips = tmp_path / "config_media_tts"
    clips.mkdir()
    monkeypatch.setenv("VOX_OUTPUT_DIR", str(clips))

    # The right directory with an unrelated name is refused.
    other = clips / "notes.txt"
    other.write_text("hello")
    resolved, err = ofu.resolve_safe_outbound_path(str(other))
    assert resolved is None
    assert err == "Path is outside allowed roots"

    # The producer's name, but not directly in the configured directory: refused.
    nested = clips / "sub"
    nested.mkdir()
    deep = nested / "vox_1.wav"
    deep.write_bytes(b"RIFF" + b"\x00" * 36)
    resolved, err = ofu.resolve_safe_outbound_path(str(deep))
    assert resolved is None
    assert err == "Path is outside allowed roots"


def test_credential_files_are_refused_inside_the_sandbox(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare checkout puts `.env` (tokens, DB and service passwords) in the root."""
    monkeypatch.delenv("VOX_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("TTS_OUTPUT_DIR", raising=False)

    for name in (".env", "server.pem", "private.key", "credentials", "id_rsa"):
        f = sandbox / name
        f.write_text("secret")
        resolved, err = ofu.resolve_safe_outbound_path(str(f))
        assert resolved is None, f"{name} must not be attachable"
        assert err == "Refusing to attach a credential or key file"

    # A credential store inside a dot-directory is refused too.
    git_dir = sandbox / ".git"
    git_dir.mkdir()
    cfg = git_dir / "config"
    cfg.write_text('[remote "origin"]')
    resolved, err = ofu.resolve_safe_outbound_path(str(cfg))
    assert resolved is None
    assert err == "Refusing to attach a credential or key file"

    # An ordinary attachment is unaffected.
    ok = sandbox / "clip.wav"
    ok.write_bytes(b"RIFF" + b"\x00" * 36)
    resolved, err = ofu.resolve_safe_outbound_path(str(ok))
    assert err is None
    assert resolved == ok.resolve()


@pytest.mark.parametrize(
    "name,expected",
    [
        ("photo.jpg", ofu.MEDIA_IMAGE),
        ("photo.jpeg", ofu.MEDIA_IMAGE),
        ("clip.mp4", ofu.MEDIA_VIDEO),
        ("song.mp3", ofu.MEDIA_AUDIO),
        ("voice.ogg", ofu.MEDIA_AUDIO),
        ("report.pdf", ofu.MEDIA_DOCUMENT),
        ("archive.bin", ofu.MEDIA_DOCUMENT),
    ],
)
def test_classify_media(name: str, expected: str) -> None:
    assert ofu.classify_media(name) == expected


def test_guess_mime_type_fallback() -> None:
    assert ofu.guess_mime_type("weird.unknownext") == "application/octet-stream"


def test_guess_mime_type_known() -> None:
    assert ofu.guess_mime_type("photo.png") == "image/png"
