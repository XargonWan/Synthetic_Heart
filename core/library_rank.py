"""Offline CPU ranking. Verify pinned sources.json hashes on first load."""

from collections import OrderedDict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from threading import Lock

ROOT = Path.home() / ".cache/synth/models/library"
LIMIT = 1000
MIN_COSINE = 0.35
_vectors = OrderedDict()
_lock = Lock()
HASHES = {
    "rank.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "rank.onnx": "e9d8ebf845c413e981c175bfe49a3bfa9b3dcce2a3ba54875ee5df5a58639fbe",
    "multi.json": "b60b6b43406a48bf3638526314f3d232d97058bc93472ff2de930d43686fa441",
    "multi.onnx": "66fc00f5f29afcaff34092e1bdd20008ca3918265a82fb9695a551e510cc4ebc",
}


def _verified(root, name):
    data = (root / name).read_bytes()
    if sha256(data).hexdigest() != HASHES[name]:
        raise RuntimeError(f"SHA-256 mismatch: {name}")
    return data


@lru_cache(maxsize=2)
def _load(root, model):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tok = Tokenizer.from_buffer(_verified(root, model + ".json"))
    tok.enable_truncation(max_length=192)
    tok.no_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(
        _verified(root, model + ".onnx"), options, providers=["CPUExecutionProvider"]
    )
    if session.get_providers() != ["CPUExecutionProvider"]:
        raise RuntimeError("CPU provider unavailable")

    def encode(text, pair=None):
        tokens = tok.encode(text, pair)
        inputs = dict(
            input_ids=tokens.ids,
            attention_mask=tokens.attention_mask,
            token_type_ids=tokens.type_ids,
        )
        feed = {k: np.asarray([v], dtype=np.int64) for k, v in inputs.items()}
        output = session.run(None, feed)[0][0]
        if pair is not None:
            return float(output[0])
        vector = output.mean(axis=0)
        return vector / max(np.linalg.norm(vector), 1e-12)

    return encode


def _passage(text, encode):
    key = sha256(text.encode()).digest()
    if key not in _vectors:
        _vectors[key] = encode(text)
        if len(_vectors) > LIMIT:
            _vectors.popitem(last=False)
    _vectors.move_to_end(key)
    return _vectors[key]


def refine(mode, query, candidates):
    """Return original rows, preserving input order for tied scores."""
    if mode not in ("deep", "multi"):
        raise ValueError("Expected deep or multi")
    if not candidates or not query.strip():
        return []
    with _lock:
        try:
            encode = _load(ROOT, "rank" if mode == "deep" else "multi")
            if mode == "deep":
                return sorted(
                    candidates[:10],
                    key=lambda row: encode(query, row["text"]),
                    reverse=True,
                )
            q = encode(query)
            scored = []
            for row in candidates[:1000]:
                score = float(q @ _passage(row["text"], encode))
                if score >= MIN_COSINE:
                    scored.append((score, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            return [row for _, row in scored[:10]]
        except Exception as exc:
            raise RuntimeError(f"Offline {mode} ranking unavailable: {exc}") from exc
