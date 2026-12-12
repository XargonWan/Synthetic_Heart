"""Which way a served VRM faces: every model Karada serves looks towards -Z.

A VRM 0.x model faces -Z and a VRM 1.0 one faces +Z. A client that loads the file as it is (the
RetroXR mod reads it with Godot's own glTF importer, no VRM add-on) has to know which of the two
it got, and the mod was written for -Z: a VRM 1.0 skin came out of the teleporter with its back to
the room and walked backwards.

The Karada server settles it where the model is served: a VRM 1.0 file leaves turned half a circle
about the vertical axis (every scene root gets a 180 degree turn, so the skinned body, the bones
and the expressions turn together), marked with ``asset.extras.synthFront`` so it is not turned
twice. A VRM 0.x file is served untouched. The file on disk is never changed: the skin keeps its
authored orientation and the turn is made on the way out.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from core.logging_utils import log_debug, log_warning

#: ``asset.extras`` key that says the file was already turned to face -Z.
FRONT_MARKER = "synthFront"

#: The turn half a circle about +Y, as a glTF quaternion (x, y, z, w).
_TURN = (0.0, 1.0, 0.0, 0.0)

_GLB_MAGIC = b"glTF"
_JSON_CHUNK = b"JSON"
_HEADER = struct.Struct("<4sII")
_CHUNK = struct.Struct("<I4s")

# What was last served, keyed by file and by what the file was like (a 28 MB model is not turned
# again for each request); a few entries are enough, one skin is active at a time.
_CACHE_SIZE = 4
_cache: "OrderedDict[Tuple[str, int, int], Optional[bytes]]" = OrderedDict()


def _quat_mul(a: Tuple[float, ...], b: Tuple[float, ...]) -> list[float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _is_unturned_vrm1(doc: Dict[str, Any]) -> bool:
    used = set(doc.get("extensionsUsed") or []) | set(
        (doc.get("extensions") or {}).keys()
    )
    if "VRMC_vrm" not in used:
        return False
    extras = (doc.get("asset") or {}).get("extras") or {}
    return FRONT_MARKER not in extras


def _turn_roots(doc: Dict[str, Any]) -> None:
    """Turn the whole model half a circle about the vertical axis (in place)."""
    nodes = doc.get("nodes") or []
    scenes = doc.get("scenes") or []
    scene_index = int(doc.get("scene", 0) or 0)
    if not scenes:
        return
    for index in scenes[scene_index].get("nodes") or []:
        node = nodes[index]
        if "matrix" in node:
            # Column-major 4x4: Ry(pi) * M negates the x and z rows.
            m = list(node["matrix"])
            for col in range(4):
                m[col * 4 + 0] = -m[col * 4 + 0]
                m[col * 4 + 2] = -m[col * 4 + 2]
            node["matrix"] = m
            continue
        node["rotation"] = _quat_mul(_TURN, tuple(node.get("rotation") or (0, 0, 0, 1)))
        if "translation" in node:
            x, y, z = node["translation"]
            node["translation"] = [-x, y, -z]
    asset = doc.setdefault("asset", {})
    extras = asset.setdefault("extras", {})
    extras[FRONT_MARKER] = "-z"


def _read_json_chunk(data: bytes) -> Optional[Tuple[Dict[str, Any], int, int]]:
    """The glTF document of a GLB and the byte range of its JSON chunk, or None."""
    if len(data) < _HEADER.size + _CHUNK.size:
        return None
    magic, _version, _length = _HEADER.unpack_from(data, 0)
    if magic != _GLB_MAGIC:
        return None
    chunk_length, chunk_type = _CHUNK.unpack_from(data, _HEADER.size)
    if chunk_type != _JSON_CHUNK:
        return None
    start = _HEADER.size + _CHUNK.size
    end = start + chunk_length
    try:
        return json.loads(data[start:end].decode("utf-8")), start, end
    except (ValueError, UnicodeDecodeError):
        return None


def faced_forward(data: bytes) -> Optional[bytes]:
    """The model turned to face -Z, or None when it already does (or is not a VRM 1.0 GLB)."""
    parsed = _read_json_chunk(data)
    if parsed is None:
        return None
    doc, start, end = parsed
    if not _is_unturned_vrm1(doc):
        return None
    _turn_roots(doc)
    payload = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    payload += b" " * ((4 - len(payload) % 4) % 4)  # chunks are 4-byte aligned
    body = data[end:]
    out = bytearray()
    out += _HEADER.pack(_GLB_MAGIC, 2, 0)
    out += _CHUNK.pack(len(payload), _JSON_CHUNK)
    out += payload
    out += body
    struct.pack_into("<I", out, 8, len(out))
    return bytes(out)


def _head_needs_turn(path: Path) -> bool:
    """Cheap check on the first bytes: does this file need the turn? (No 28 MB read for a 0.x model.)"""
    with open(path, "rb") as handle:
        head = handle.read(_HEADER.size + _CHUNK.size)
        if len(head) < _HEADER.size + _CHUNK.size:
            return False
        magic, _version, _length = _HEADER.unpack_from(head, 0)
        chunk_length, chunk_type = _CHUNK.unpack_from(head, _HEADER.size)
        if magic != _GLB_MAGIC or chunk_type != _JSON_CHUNK:
            return False
        try:
            doc = json.loads(handle.read(chunk_length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return False
    return _is_unturned_vrm1(doc)


def served_bytes(path: Path) -> Optional[bytes]:
    """What to send for the model at *path*: the turned bytes, or None to send the file as it is."""
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    result: Optional[bytes] = None
    try:
        if _head_needs_turn(path):
            result = faced_forward(path.read_bytes())
            if result is not None:
                log_debug(f"[vrm_front] {path.name}: VRM 1.0 turned to face -Z")
    except Exception as exc:  # a model that cannot be read is sent as it is
        log_warning(f"[vrm_front] could not turn {path}: {exc}")
        result = None
    _cache[key] = result
    while len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)
    return result


def served_digest(path: Path) -> Tuple[str, int]:
    """SHA-256 and size of what is served for *path* (the turned bytes for a VRM 1.0 model)."""
    data = served_bytes(path)
    if data is None:
        data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


class VrmFrontStaticFiles(StaticFiles):
    """StaticFiles that serves a ``.vrm`` facing -Z (see the module docstring)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path.lower().endswith(".vrm") and scope.get("method") in ("GET", "HEAD"):
            try:
                full_path, stat_result = await run_in_threadpool(self.lookup_path, path)
            except Exception:
                return await super().get_response(path, scope)
            if stat_result is not None:
                data = await run_in_threadpool(served_bytes, Path(full_path))
                if data is not None:
                    headers = {
                        "Cache-Control": "no-cache",
                        "ETag": '"%s"'
                        % hashlib.sha256(
                            data[:4096] + len(data).to_bytes(8, "little")
                        ).hexdigest()[:32],
                    }
                    return Response(
                        content=data if scope["method"] == "GET" else b"",
                        media_type="model/gltf-binary",
                        headers={**headers, "Content-Length": str(len(data))},
                    )
        return await super().get_response(path, scope)
