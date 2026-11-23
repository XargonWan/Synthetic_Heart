"""Frozen wire helpers for the Little Farm / SyntH bridge (protocol v1).

This module is deliberately dependency-free (stdlib only) and contains no
SyntH core imports.  It implements the parent-owned wire contract in
``PROTOCOL.md``: framing limits, identifier rules, finite-value checks,
canonical fingerprints and strict frame validation.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict

PROTOCOL_VERSION = 1

#: Maximum UTF-8 byte size of a single text frame.
MAX_FRAME_BYTES = 65536

#: Identifier strings: 1..128 chars, safe alphanumerics plus "_" and "-".
#: ``fullmatch`` is used so a trailing newline cannot sneak past a ``$`` anchor.
MAX_ID_LENGTH = 128
_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")

#: Bounds for command ``args`` payloads.
MAX_TEXT_LENGTH = 4096
MAX_DEPTH = 6
MAX_CONTAINER_ITEMS = 256

FRAME_TYPES = frozenset({"hello", "welcome", "command", "command_result", "error", "speech"})

TERMINAL_STATUSES = frozenset({"committed", "refused", "cancelled"})
INTERMEDIATE_STATUSES = frozenset({"accepted", "running"})
RESULT_STATUSES = TERMINAL_STATUSES | INTERMEDIATE_STATUSES | frozenset({"unknown"})

_SPEECH_KEYS = frozenset(
    {"type", "protocol", "session_id", "world_epoch", "speech_id", "text", "audio"}
)
_AUDIO_KEYS = frozenset({"path", "duration_s", "lipsync", "port"})
#: Optional explicit tts-play HTTP port carried in speech.audio.
MIN_AUDIO_PORT = 1
MAX_AUDIO_PORT = 65535
MAX_AUDIO_PATH_LENGTH = 512
MAX_LIPSYNC_BYTES = 2048

_HELLO_KEYS = frozenset(
    {"type", "protocol", "world_id", "world_epoch", "game_build", "capabilities"}
)
_COMMAND_KEYS = frozenset(
    {
        "type",
        "protocol",
        "session_id",
        "world_epoch",
        "intent_id",
        "attempt_id",
        "verb",
        "args",
    }
)
_RESULT_KEYS = frozenset(
    {
        "type",
        "protocol",
        "session_id",
        "world_epoch",
        "intent_id",
        "attempt_id",
        "status",
        "ok",
        "detail",
        "data",
    }
)


class ProtocolError(Exception):
    """A frame violated the frozen wire contract.

    ``code`` is a stable machine-readable slug; ``detail`` is bounded plain
    text safe to surface in a close reason.
    """

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail or code
        super().__init__("%s: %s" % (code, self.detail))


def is_identifier(value: Any) -> bool:
    """True when ``value`` is a protocol-safe identifier string.

    ``fullmatch`` rejects values with trailing newlines or other characters
    that a ``$``-anchored ``match`` would wrongly accept.
    """
    return isinstance(value, str) and _IDENTIFIER_RE.fullmatch(value) is not None


def _check_keys(frame: Dict[str, Any], allowed: frozenset, where: str) -> None:
    unknown = set(frame) - allowed
    if unknown:
        raise ProtocolError("bad_schema", "%s has unknown keys" % where)


def _check_finite(value: Any, depth: int = 0, where: str = "value") -> None:
    """Reject NaN/Infinity, non-JSON scalars, and unbounded nesting."""
    if depth > MAX_DEPTH:
        raise ProtocolError("bad_schema", "%s exceeds max depth" % where)
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ProtocolError("bad_schema", "%s is not finite" % where)
        return
    if isinstance(value, int):
        return
    if isinstance(value, str):
        if len(value) > MAX_TEXT_LENGTH:
            raise ProtocolError("bad_schema", "%s exceeds max text length" % where)
        return
    if isinstance(value, list):
        if len(value) > MAX_CONTAINER_ITEMS:
            raise ProtocolError("bad_schema", "%s exceeds max items" % where)
        for index, item in enumerate(value):
            _check_finite(item, depth + 1, "%s[%d]" % (where, index))
        return
    if isinstance(value, dict):
        if len(value) > MAX_CONTAINER_ITEMS:
            raise ProtocolError("bad_schema", "%s exceeds max keys" % where)
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProtocolError("bad_schema", "%s has non-string key" % where)
            _check_finite(item, depth + 1, "%s.%s" % (where, key))
        return
    raise ProtocolError("bad_schema", "%s has unsupported type" % where)


def canonical_json(value: Any) -> str:
    """Canonical JSON: sorted keys, tight separators, no NaN/Infinity."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise ProtocolError("bad_schema", "value is not canonicalizable") from exc


def fingerprint(verb: Any, args: Any) -> str:
    """Stable SHA-256 fingerprint of a normalized verb/args pair.

    Key order is normalized, so retries of the same logical intent produce the
    same fingerprint while a changed argument produces a conflict.
    """
    import hashlib

    if not is_identifier(verb):
        raise ProtocolError("bad_schema", "verb is not a valid name")
    if not isinstance(args, dict):
        raise ProtocolError("bad_schema", "args must be an object")
    _check_finite(args, 0, "args")
    payload = canonical_json({"verb": verb, "args": args})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_frame_bytes(raw: Any) -> str:
    """Enforce the UTF-8 byte limit before parsing."""
    if not isinstance(raw, (str, bytes, bytearray)):
        raise ProtocolError("bad_frame", "frame is not text")
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("bad_frame", "frame is not utf-8") from exc
    size = len(raw.encode("utf-8"))
    if size > MAX_FRAME_BYTES:
        raise ProtocolError("frame_too_big", "frame exceeds %d bytes" % MAX_FRAME_BYTES)
    return raw


def parse_frame(raw: Any) -> Dict[str, Any]:
    """Parse a text frame into a JSON object, rejecting anything else."""
    text = validate_frame_bytes(raw)
    try:
        frame = json.loads(text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ProtocolError("bad_json", "frame is not valid JSON") from exc
    if not isinstance(frame, dict):
        raise ProtocolError("bad_schema", "frame must be a JSON object")
    return frame


def _check_protocol(value: Any) -> None:
    """Protocol must be the integer 1; ``True`` is not accepted as 1."""
    if isinstance(value, bool) or not isinstance(value, int) or value != PROTOCOL_VERSION:
        raise ProtocolError("bad_protocol", "unsupported protocol version")


def _check_status_ok(status: Any, ok: Any) -> None:
    """Enforce status/ok consistency for terminal and intermediate results."""
    if status == "committed" and ok is not True:
        raise ProtocolError("bad_status", "committed result must set ok=true")
    if status in ("refused", "cancelled", "unknown") and ok is not False:
        raise ProtocolError("bad_status", "%s result must set ok=false" % status)
    if status in INTERMEDIATE_STATUSES and ok is True:
        raise ProtocolError("bad_status", "%s must not report ok=true" % status)


def validate_hello(frame: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a Game -> Synth ``hello`` frame."""
    _check_keys(frame, _HELLO_KEYS, "hello")
    if frame.get("type") != "hello":
        raise ProtocolError("bad_type", "expected type hello")
    _check_protocol(frame.get("protocol"))
    for key in ("world_id", "world_epoch", "game_build"):
        if not is_identifier(frame.get(key)):
            raise ProtocolError("bad_schema", "%s is not a valid identifier" % key)
    capabilities = frame.get("capabilities")
    if not isinstance(capabilities, list):
        raise ProtocolError("bad_schema", "capabilities must be a list")
    if len(capabilities) > MAX_CONTAINER_ITEMS:
        raise ProtocolError("bad_schema", "capabilities too large")
    for item in capabilities:
        if not is_identifier(item):
            raise ProtocolError("bad_schema", "invalid capability name")
    return frame


def validate_command(frame: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a Synth -> Game ``command`` frame."""
    _check_keys(frame, _COMMAND_KEYS, "command")
    if frame.get("type") != "command":
        raise ProtocolError("bad_type", "expected type command")
    _check_protocol(frame.get("protocol"))
    for key in ("session_id", "world_epoch", "intent_id", "attempt_id"):
        if not is_identifier(frame.get(key)):
            raise ProtocolError("bad_schema", "%s is not a valid identifier" % key)
    if not is_identifier(frame.get("verb")):
        raise ProtocolError("bad_schema", "verb is not a valid name")
    args = frame.get("args")
    if not isinstance(args, dict):
        raise ProtocolError("bad_schema", "args must be an object")
    _check_finite(args, 0, "args")
    return frame


def validate_result(frame: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a Game -> Synth ``command_result`` frame."""
    _check_keys(frame, _RESULT_KEYS, "command_result")
    if frame.get("type") != "command_result":
        raise ProtocolError("bad_type", "expected type command_result")
    _check_protocol(frame.get("protocol"))
    for key in ("session_id", "world_epoch", "intent_id", "attempt_id"):
        if not is_identifier(frame.get(key)):
            raise ProtocolError("bad_schema", "%s is not a valid identifier" % key)
    status = frame.get("status")
    if status not in RESULT_STATUSES:
        raise ProtocolError("bad_status", "unknown result status")
    if not isinstance(frame.get("ok"), bool):
        raise ProtocolError("bad_schema", "ok must be a boolean")
    _check_status_ok(status, frame.get("ok"))
    if not isinstance(frame.get("detail"), str):
        raise ProtocolError("bad_schema", "detail must be a string")
    data = frame.get("data")
    if not isinstance(data, dict):
        raise ProtocolError("bad_schema", "data must be an object")
    _check_finite(data, 0, "data")
    return frame


def validate_speech(frame: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a Synth -> Game ``speech`` notification (T7 amendment)."""
    _check_keys(frame, _SPEECH_KEYS, "speech")
    if frame.get("type") != "speech":
        raise ProtocolError("bad_type", "expected type speech")
    _check_protocol(frame.get("protocol"))
    for key in ("session_id", "world_epoch", "speech_id"):
        if not is_identifier(frame.get(key)):
            raise ProtocolError("bad_schema", "%s is not a valid identifier" % key)
    text = frame.get("text")
    if not isinstance(text, str) or len(text) > MAX_TEXT_LENGTH:
        raise ProtocolError("bad_schema", "text must be bounded plain text")
    audio = frame.get("audio")
    if audio is not None:
        if not isinstance(audio, dict):
            raise ProtocolError("bad_schema", "audio must be an object")
        _check_keys(audio, _AUDIO_KEYS, "speech.audio")
        _validate_audio_path(audio.get("path"))
        if "port" in audio:
            port = audio["port"]
            if (isinstance(port, bool) or not isinstance(port, int)
                    or not (MIN_AUDIO_PORT <= port <= MAX_AUDIO_PORT)):
                raise ProtocolError("bad_schema", "audio.port must be an integer 1..65535")
        if "duration_s" in audio:
            dur = audio["duration_s"]
            if (isinstance(dur, bool) or not isinstance(dur, (int, float))
                    or not math.isfinite(float(dur)) or float(dur) < 0.0):
                raise ProtocolError("bad_schema", "duration_s must be finite and non-negative")
        if "lipsync" in audio:
            lipsync = audio["lipsync"]
            if not isinstance(lipsync, dict):
                raise ProtocolError("bad_schema", "lipsync must be an object")
            _check_finite(lipsync, 0, "speech.audio.lipsync")
            if len(canonical_json(lipsync).encode("utf-8")) > MAX_LIPSYNC_BYTES:
                raise ProtocolError("bad_schema", "lipsync exceeds max size")
    return frame


def _validate_audio_path(path: Any) -> None:
    """Root-relative, bounded same-host URL path; never an absolute URL."""
    if not isinstance(path, str) or not path or len(path) > MAX_AUDIO_PATH_LENGTH:
        raise ProtocolError("bad_schema", "audio.path is not bounded")
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ProtocolError("bad_schema", "audio.path must be root-relative")
    if "://" in path or "?" in path or "#" in path or any(ord(c) < 32 for c in path):
        raise ProtocolError("bad_schema", "audio.path contains an illegal component")


def build_speech_frame(session_id: str, world_epoch: str, speech_id: str,
                       text: str, audio: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Build and validate one speech frame (never raises on caller data)."""
    frame: Dict[str, Any] = {
        "type": "speech", "protocol": PROTOCOL_VERSION,
        "session_id": session_id, "world_epoch": world_epoch,
        "speech_id": speech_id, "text": text,
    }
    if audio:
        frame["audio"] = dict(audio)
    return validate_speech(frame)


def error_frame(code: str, detail: str, **extra: Any) -> Dict[str, Any]:
    """Build a bounded ``error`` frame."""
    frame = {"type": "error", "protocol": PROTOCOL_VERSION, "code": code, "detail": detail}
    frame.update(extra)
    return frame
