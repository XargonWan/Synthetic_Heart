"""A spoken reply that goes to a chat instead of a call is sent in the format the chat takes."""

from __future__ import annotations

import io
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core import interface_traits as it
from core import voice_delivery
from core.extensions.manifest import ManifestError, parse_manifest_text

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg is not installed"
)


def wav(path: Path, seconds: float = 0.5) -> Path:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(b"\x10\x00\x20\x00" * int(24000 * seconds / 2))
    path.write_bytes(buffer.getvalue())
    return path


class Target:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.files: list[bytes] = []

    async def send_message(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)
        self.files.append(Path(payload["media"][0]).read_bytes())


@pytest.fixture(autouse=True)
def declared():
    it.register_traits("voicechat", it.InterfaceTraits(voice_format="ogg_opus"))
    it.register_traits("plainchat", it.InterfaceTraits())
    yield
    it.clear_declared_traits()


@pytest.mark.asyncio
@needs_ffmpeg
async def test_speech_to_a_chat_that_wants_opus_is_converted_and_sent_as_a_voice_note(
    tmp_path: Path,
) -> None:
    clip = wav(tmp_path / "vox_1.wav")
    target = Target()
    await voice_delivery.send_speech(target, "voicechat", "voicechat/42", clip, "Ciao")
    (payload,) = target.sent
    assert payload["send_as_voice"] is True and payload["text"] == "Ciao"
    assert payload["media"][0].endswith(".ogg")
    assert target.files[0][:4] == b"OggS"  # what Telegram needs for a voice note
    assert not Path(payload["media"][0]).exists()  # the converted copy is cleaned up
    assert clip.exists()  # the engine's clip is not ours to delete


@pytest.mark.asyncio
async def test_a_refused_voice_message_is_reported_not_logged_as_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(voice_delivery, "log_warning", warnings.append)

    class Refusing:
        async def send_message(self, payload: dict[str, Any]) -> bool:
            return False

    await voice_delivery.send_speech(
        Refusing(), "plainchat", "plainchat/42", wav(tmp_path / "vox_1.wav"), None
    )
    assert any("did not take" in line for line in warnings)


@pytest.mark.asyncio
async def test_an_interface_that_declares_no_format_gets_the_clip_as_it_is(
    tmp_path: Path,
) -> None:
    clip = wav(tmp_path / "vox_2.wav")
    target = Target()
    await voice_delivery.send_speech(target, "plainchat", "plainchat/1", clip, None)
    assert target.sent[0]["media"] == [str(clip)] and target.sent[0]["send_as_voice"]


@pytest.mark.asyncio
async def test_without_ffmpeg_the_original_clip_is_sent_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_delivery.shutil, "which", lambda name: None)
    clip = wav(tmp_path / "vox_3.wav")
    target = Target()
    await voice_delivery.send_speech(target, "voicechat", "voicechat/1", clip, "x")
    assert target.sent[0]["media"] == [str(clip)]


@pytest.mark.asyncio
@needs_ffmpeg
async def test_a_clip_ffmpeg_cannot_read_is_sent_as_it_is(tmp_path: Path) -> None:
    clip = tmp_path / "vox_4.wav"
    clip.write_bytes(b"this is not audio")
    target = Target()
    await voice_delivery.send_speech(target, "voicechat", "voicechat/1", clip, "x")
    assert target.sent[0]["media"] == [str(clip)]
    assert not (tmp_path / "vox_4.ogg").exists()


@pytest.mark.asyncio
async def test_a_clip_already_in_the_wanted_container_is_not_converted(
    tmp_path: Path,
) -> None:
    clip = tmp_path / "vox_5.ogg"
    clip.write_bytes(b"OggS-already")
    assert await voice_delivery.convert_for("voicechat", clip) is None


class TestManifest:
    BASE = (
        'schema = 1\n[extension]\nid = "dev/x"\nname = "x"\nversion = "1.0.0"\n'
        '[compat]\ncore_api = ">=0.1"\n[[provides.interfaces]]\nid = "chatty"\n'
        'paths = ["chatty/{chat}"]\n'
    )

    def test_the_format_is_declared(self) -> None:
        manifest = parse_manifest_text(self.BASE + 'voice_format = "ogg_opus"\n')
        assert manifest.provides.interfaces[0].voice_format == "ogg_opus"

    def test_an_unknown_format_is_refused(self) -> None:
        with pytest.raises(ManifestError, match="voice_format"):
            parse_manifest_text(self.BASE + 'voice_format = "wma"\n')


class TestMediaExtensions:
    """``media_extensions``: the attachments an interface's chats take."""

    BASE = TestManifest.BASE

    def test_the_extensions_are_declared(self) -> None:
        manifest = parse_manifest_text(
            self.BASE + 'media_extensions = ["pdf", "txt"]\n'
        )
        assert manifest.provides.interfaces[0].media_extensions == ("pdf", "txt")

    def test_none_declared_means_any(self) -> None:
        manifest = parse_manifest_text(self.BASE)
        assert manifest.provides.interfaces[0].media_extensions == ()

    @pytest.mark.parametrize("bad", ['".pdf"', '"PDF"', '"p/df"', '""'])
    def test_an_extension_written_wrong_is_refused(self, bad: str) -> None:
        with pytest.raises(ManifestError, match="media_extensions"):
            parse_manifest_text(self.BASE + f"media_extensions = [{bad}]\n")

    def test_the_traits_an_extension_registers_carry_them(self) -> None:
        from core.extensions.interfaces import _traits_for

        manifest = parse_manifest_text(self.BASE + 'media_extensions = ["pdf"]\n')
        ctx = SimpleNamespace(manifest=manifest)
        assert _traits_for(ctx, "chatty").media_extensions == ("pdf",)  # type: ignore[arg-type]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
class TestVoiceMediaThroughSendMessage:
    """Audio sent *as a voice message* becomes the chat's voice format; audio sent as a file
    (a track a person asked for) is left as it is."""

    @pytest.fixture(autouse=True)
    def declared(self) -> Any:
        it.clear_declared_traits()
        it.register_traits("voicechat", it.InterfaceTraits(voice_format="ogg_opus"))
        yield
        it.clear_declared_traits()

    class Iface:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.existed: list[bool] = []

        def send_message(
            self, payload: dict[str, Any], original_message: Any = None
        ) -> bool:
            self.sent.append(dict(payload))
            self.existed.append(all(Path(p).exists() for p in payload.get("media", [])))
            return True

        def send_file(self, payload: Any) -> bool:
            return True

        def send_voice(self, payload: Any) -> bool:
            return True

    async def send(
        self, monkeypatch: Any, tmp_path: Path, payload: dict[str, Any]
    ) -> Iface:
        import core.action_parser as ap
        import core.core_initializer as ci

        iface = self.Iface()
        monkeypatch.setitem(ci.INTERFACE_REGISTRY, "voicechat", iface)
        await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"interface_path": "voicechat/1", **payload},
            },
            context={},
            bot=None,
            original_message=None,
        )
        return iface

    @pytest.mark.asyncio
    async def test_audio_sent_as_a_voice_message_is_converted_and_cleaned_up(
        self, monkeypatch: Any, tmp_path: Path
    ) -> None:
        clip = wav(tmp_path / "track.wav")
        iface = await self.send(
            monkeypatch, tmp_path, {"media": str(clip), "send_as_voice": True}
        )
        [sent] = iface.sent
        assert sent["media"] == [str(tmp_path / "track.ogg")] and iface.existed == [
            True
        ]
        assert not (tmp_path / "track.ogg").exists()  # the temporary copy is gone
        assert clip.exists()  # the original is never touched

    @pytest.mark.asyncio
    async def test_audio_sent_as_a_file_is_not_turned_into_a_voice_message(
        self, monkeypatch: Any, tmp_path: Path
    ) -> None:
        track = tmp_path / "song.mp3"
        track.write_bytes(b"ID3 a track somebody asked for")
        iface = await self.send(monkeypatch, tmp_path, {"media": [str(track)]})
        [sent] = iface.sent
        assert sent["media"] == [str(track)] and not sent.get("send_as_voice")
        assert list(tmp_path.glob("*.ogg")) == []

    @pytest.mark.asyncio
    async def test_a_file_that_is_not_audio_is_left_alone_even_in_a_voice_message(
        self, monkeypatch: Any, tmp_path: Path
    ) -> None:
        doc = tmp_path / "notes.pdf"
        doc.write_bytes(b"%PDF-1.4")
        iface = await self.send(
            monkeypatch, tmp_path, {"media": [str(doc)], "send_as_voice": True}
        )
        assert iface.sent[0]["media"] == [str(doc)]
