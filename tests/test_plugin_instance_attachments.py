"""Tests for inbound text-attachment content injection into the Fast Lane turn."""

import base64
from types import SimpleNamespace

from core.plugin_instance import (
    _TEXT_ATTACHMENT_MAX_CHARS,
    _inject_text_attachment_content,
)


def test_injects_text_attachment_content():
    msg = SimpleNamespace(text="Please read this and tell me what you think")
    attachments = [
        {
            "mime_type": "text/markdown",
            "filename": "TEMP_synth_feature_ideas.md",
            "data": base64.b64encode(b"# Ideas\n- make the agent better\n").decode(),
        }
    ]

    assert _inject_text_attachment_content(msg, attachments) is True
    assert "[Attachment: TEMP_synth_feature_ideas.md]" in msg.text
    assert "make the agent better" in msg.text
    assert msg.text.startswith("Please read this and tell me what you think")


def test_skips_non_text_attachments():
    msg = SimpleNamespace(text="Check this out")
    attachments = [
        # PDF (not text/*) and a broken base64 payload must both be skipped.
        {
            "mime_type": "application/pdf",
            "filename": "doc.pdf",
            "data": base64.b64encode(b"%PDF-1.4 fake").decode(),
        },
        {"mime_type": "text/plain", "filename": "broken.txt", "data": "!!not b64!!"},
        {"mime_type": "text/plain", "filename": "empty.txt", "data": ""},
    ]

    assert _inject_text_attachment_content(msg, attachments) is False
    assert msg.text == "Check this out"


def test_bounds_total_content():
    msg = SimpleNamespace(text="")
    long_content = "x" * (_TEXT_ATTACHMENT_MAX_CHARS + 5000)
    attachments = [
        {
            "mime_type": "text/plain",
            "filename": "huge.txt",
            "data": base64.b64encode(long_content.encode()).decode(),
        }
    ]

    assert _inject_text_attachment_content(msg, attachments) is True
    assert len(msg.text) <= _TEXT_ATTACHMENT_MAX_CHARS


def test_fail_safe_never_raises():
    # Non-dict attachments and a message without a settable text must not raise.
    assert _inject_text_attachment_content(None, [{"mime_type": "text/plain"}]) is False
    assert _inject_text_attachment_content(SimpleNamespace(text="hi"), "junk") is False


def test_a_file_no_engine_can_read_is_announced_with_where_it_is(tmp_path, monkeypatch):
    """An ODT (no engine takes it as input) used to be dropped without a word: the synth
    never learned it came with the message. It is copied into the sandbox and named."""
    from core import plugin_instance
    from core.plugin_instance import _announce_unopened_attachments

    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    monkeypatch.setattr(plugin_instance, "agent_fs_roots", lambda: [sandbox])
    book = tmp_path / "media" / "Volume_4_-_Doin_It_Right.odt"
    book.parent.mkdir()
    book.write_bytes(b"PK" + b"x" * 36_197)
    photo = tmp_path / "media" / "photo.png"
    photo.write_bytes(b"\x89PNG")
    msg = SimpleNamespace(
        text="Ok, come proseguiamo?",
        attachments=[
            {
                "path": str(book),
                "filename": "Volume 4 - Doin It Right.odt",
                "mime_type": "application/vnd.oasis.opendocument.text",
            },
            {"path": str(photo), "filename": "photo.png", "mime_type": "image/png"},
        ],
    )

    assert _announce_unopened_attachments(msg) == 1
    assert msg.text.startswith("Ok, come proseguiamo?\n\n[Attachment ")
    assert '"Volume 4 - Doin It Right.odt"' in msg.text and "35 KB" in msg.text
    assert "photo.png" not in msg.text  # an image goes through Iris, not this note
    [copy] = list((sandbox / "attachments").iterdir())
    assert str(copy) in msg.text and copy.read_bytes() == book.read_bytes()
    # a short name the model can copy back without a slip, with the extension kept
    assert copy.suffix == ".odt" and len(copy.name) <= 14 and "Volume" not in copy.name
    assert "document_" not in msg.text  # the Core names no plugin's action
    assert "copy it, do not retype it" in msg.text and "sub-agent" not in msg.text


def test_nothing_is_announced_when_every_attachment_is_readable(tmp_path, monkeypatch):
    from core import plugin_instance
    from core.plugin_instance import _announce_unopened_attachments

    monkeypatch.setattr(plugin_instance, "agent_fs_roots", lambda: [tmp_path])
    note = tmp_path / "n.md"
    note.write_text("hello")
    msg = SimpleNamespace(
        text="read",
        attachments=[
            {"path": str(note), "filename": "n.md", "mime_type": "text/markdown"}
        ],
    )
    assert _announce_unopened_attachments(msg) == 0 and msg.text == "read"
    assert _announce_unopened_attachments(SimpleNamespace(text="hi")) == 0


def test_an_announced_file_sends_the_turn_to_the_agent_lane_with_its_path() -> None:
    from core.plugin_instance import _route_unopened_attachments

    msg = SimpleNamespace(
        text="look", unopened_attachment_paths=["/app/attachments/att1.odt"]
    )
    context: dict = {"attachment_paths": ["/app/attachments/other.pdf"]}
    _route_unopened_attachments(msg, context)
    assert context["agent_needed"] is True
    assert context["attachment_paths"] == [
        "/app/attachments/other.pdf",
        "/app/attachments/att1.odt",
    ]
    _route_unopened_attachments(msg, context)  # idempotent
    assert context["attachment_paths"].count("/app/attachments/att1.odt") == 1


def test_a_turn_without_an_announced_file_is_not_routed() -> None:
    from core.plugin_instance import _route_unopened_attachments

    context: dict = {}
    _route_unopened_attachments(SimpleNamespace(text="hi"), context)
    _route_unopened_attachments(SimpleNamespace(unopened_attachment_paths=[]), context)
    _route_unopened_attachments(SimpleNamespace(unopened_attachment_paths=["/x"]), None)
    assert context == {}
