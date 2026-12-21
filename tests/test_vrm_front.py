"""Karada serves every VRM facing -Z: a VRM 1.0 model is turned half a circle on the way out."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import vrm_front
from core.vrm_front import (
    FRONT_MARKER,
    VrmFrontStaticFiles,
    faced_forward,
    served_bytes,
)


def _glb(doc: dict[str, Any], binary: bytes = b"BINARYDATA") -> bytes:
    payload = json.dumps(doc).encode()
    payload += b" " * ((4 - len(payload) % 4) % 4)
    binary += b"\0" * ((4 - len(binary) % 4) % 4)
    body = struct.pack("<I4s", len(payload), b"JSON") + payload
    body += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


def _vrm1() -> dict[str, Any]:
    return {
        "asset": {"version": "2.0"},
        "extensionsUsed": ["VRMC_vrm"],
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "Root", "children": [2]},
            {"name": "Body", "translation": [1.0, 2.0, 3.0], "rotation": [0, 0, 0, 1]},
            {"name": "Hips"},
        ],
    }


def _doc(data: bytes) -> dict[str, Any]:
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20 : 20 + length])


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    vrm_front._cache.clear()


def test_a_vrm1_model_is_turned_about_the_vertical_axis() -> None:
    out = faced_forward(_glb(_vrm1()))
    assert out is not None
    doc = _doc(out)
    root, body = doc["nodes"][0], doc["nodes"][1]
    assert root["rotation"] == pytest.approx([0, 1, 0, 0])
    assert body["rotation"] == pytest.approx([0, 1, 0, 0])
    assert body["translation"] == [-1.0, 2.0, -3.0]
    assert doc["asset"]["extras"][FRONT_MARKER] == "-z"


def test_the_binary_chunk_and_the_length_survive() -> None:
    src = _glb(_vrm1(), binary=b"x" * 1001)
    out = faced_forward(src)
    assert out is not None
    assert struct.unpack_from("<I", out, 8)[0] == len(out)
    assert out.endswith(
        src[-1004:]
    )  # the binary chunk, padded, is carried over untouched


def test_a_model_turned_once_is_not_turned_again() -> None:
    once = faced_forward(_glb(_vrm1()))
    assert once is not None
    assert faced_forward(once) is None


def test_a_vrm0_model_is_served_as_it_is() -> None:
    doc = _vrm1()
    doc["extensionsUsed"] = ["VRM"]
    assert faced_forward(_glb(doc)) is None


def test_something_that_is_not_a_glb_is_left_alone() -> None:
    assert faced_forward(b"not a model at all, just bytes") is None
    assert faced_forward(b"") is None


def test_a_node_with_a_matrix_has_its_x_and_z_rows_negated() -> None:
    doc = _vrm1()
    doc["nodes"][1] = {
        "name": "Body",
        "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1],
    }
    out = faced_forward(_glb(doc))
    assert out is not None
    assert _doc(out)["nodes"][1]["matrix"] == [
        -1,
        0,
        0,
        0,
        0,
        1,
        0,
        0,
        0,
        0,
        -1,
        0,
        -5,
        6,
        -7,
        1,
    ]


def test_served_bytes_reads_the_file_once_per_state(tmp_path: Path) -> None:
    path = tmp_path / "m.vrm"
    path.write_bytes(_glb(_vrm1()))
    first = served_bytes(path)
    assert first is not None and served_bytes(path) is first
    path.write_bytes(_glb(_vrm1(), binary=b"y" * 50))  # another file in the same place
    assert served_bytes(path) is not first


def test_the_static_mount_serves_the_turned_model_and_leaves_the_file_alone(
    tmp_path: Path,
) -> None:
    src = _glb(_vrm1())
    (tmp_path / "one.vrm").write_bytes(src)
    zero = _vrm1()
    zero["extensionsUsed"] = ["VRM"]
    (tmp_path / "zero.vrm").write_bytes(_glb(zero))
    (tmp_path / "note.txt").write_text("hello")
    app = FastAPI()
    app.mount("/avatars", VrmFrontStaticFiles(directory=str(tmp_path)))
    client = TestClient(app)

    turned = client.get("/avatars/one.vrm")
    assert turned.status_code == 200
    assert _doc(turned.content)["asset"]["extras"][FRONT_MARKER] == "-z"
    assert (tmp_path / "one.vrm").read_bytes() == src
    assert client.head("/avatars/one.vrm").headers["content-length"] == str(
        len(turned.content)
    )
    assert client.get("/avatars/zero.vrm").content == _glb(zero)
    assert client.get("/avatars/note.txt").text == "hello"
    assert client.get("/avatars/missing.vrm").status_code == 404


def test_the_asset_manifest_hashes_what_is_served(tmp_path: Path) -> None:
    from core import karada_api

    skin = tmp_path / "Xmas"
    skin.mkdir()
    (skin / "model.vrm").write_bytes(_glb(_vrm1()))
    karada_api.invalidate_manifest_cache()
    try:
        entry = karada_api._build_asset_manifest(tmp_path)["assets"][
            "/skins/Xmas/model.vrm"
        ]
    finally:
        karada_api.invalidate_manifest_cache()
    served = served_bytes(skin / "model.vrm")
    assert served is not None
    import hashlib

    assert entry["hash"] == "sha256:" + hashlib.sha256(served).hexdigest()
    assert entry["size"] == len(served)
