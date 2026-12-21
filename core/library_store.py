"""Standalone library database. Only current, nonblank lines enter FTS."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid


def _string(value):
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("invalid string")
    value.encode("utf8")
    return value


def _chat(item):
    if type(item.get("chat")) is not bool:
        raise ValueError("chat must be boolean")
    return item["chat"]


def _mutate(db, op, item, seen):
    if not isinstance(item, dict) or "revision" not in item:
        raise ValueError("document and revision required")
    name = _string(item.get("name"))
    key = unicodedata.normalize("NFC", name).casefold()
    if (
        name != name.strip()
        or not Path(key).stem.strip(" .")
        or Path(key).suffix not in (".md", ".txt")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or key in seen
    ):
        raise ValueError("invalid or duplicate document name")
    seen.add(key)
    old = db.execute("SELECT * FROM documents WHERE id=?", (key,)).fetchone()
    rev = item["revision"]
    if old is None:
        if op != "save" or rev is not None:
            raise ValueError("document not found")
    elif rev != old["revision"] or name != old["name"]:
        raise ValueError("revision conflict")

    if op == "grant" and "automatic" in item:
        if type(item["automatic"]) is not bool:
            raise ValueError("invalid grant")
        db.execute(
            "UPDATE documents SET automatic=? WHERE id=?",
            (
                2
                if item["automatic"] and item.get("all_interfaces") is True
                else int(item["automatic"]),
                key,
            ),
        )
        return
    if op == "grant":
        db.execute("UPDATE documents SET chat=? WHERE id=?", (_chat(item), key))
        return
    if op == "save":
        text = _string(item.get("text"))
        if len(text.encode("utf8")) > 8 * 1024 * 1024:
            raise ValueError("document exceeds 8 MiB")
        previous = old["body"] if old else None
        if text == previous:
            return
    elif op == "undo":
        text, previous = old["previous"], None
        if text is None:
            raise ValueError("nothing to undo")
    if old:
        db.execute("DELETE FROM passages WHERE revision=?", (rev,))
    if op == "remove":
        db.execute("DELETE FROM documents WHERE id=?", (key,))
        return
    revision = uuid.uuid4().hex
    db.execute(
        """INSERT OR REPLACE INTO documents
                  (id,name,revision,body,previous,chat) VALUES (?,?,?,?,?,0)""",
        (key, name, revision, text, previous),
    )
    db.executemany(
        "INSERT INTO passages(revision,line,text) VALUES (?,?,?)",
        (
            (revision, n, line)
            for n, line in enumerate(text.splitlines(), 1)
            if line.strip()
        ),
    )


def _search(db, payload):
    mode = payload.get("mode")
    query = _string(payload.get("query"))
    if mode not in ("fast", "deep", "multi") or not query.strip():
        raise ValueError("invalid search")
    args = [_chat(payload)]
    sql = """SELECT d.name, passages.line, passages.text, d.revision
             FROM passages JOIN documents d ON passages.revision=d.revision
             WHERE (?=0 OR d.chat=1)"""
    if mode == "multi":
        sql += " ORDER BY passages.rowid LIMIT 1001"
    else:
        # Treat input as literal terms, never as FTS operators.
        args.append(
            " OR ".join('"' + term.replace('"', '""') + '"' for term in query.split())
        )
        sql += " AND passages MATCH ? ORDER BY bm25(passages), passages.rowid"
        sql += " LIMIT 10"
    hits = [dict(row) for row in db.execute(sql, args)]
    if mode == "multi" and len(hits) > 1000:
        raise ValueError("multi supports at most 1000 authorized passages")
    if mode != "fast":
        try:
            from .library_rank import refine
        except ImportError as exc:
            raise RuntimeError("library ranking unavailable") from exc
        hits = refine(mode, query, hits)
    return {"hits": hits, "mode": mode}


class Library:
    def __init__(self, path: Path):
        self.path = path

    def run(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("payload required")
        op = payload.get("op")
        if op not in ("list", "save", "remove", "grant", "undo", "search"):
            raise ValueError("invalid operation")
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS documents(
                    id TEXT PRIMARY KEY, name TEXT, revision TEXT UNIQUE,
                    body TEXT, previous TEXT, chat INTEGER)""")
                db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS passages USING
                    fts5(revision UNINDEXED, line UNINDEXED, text)""")
                if not any(
                    row[1] == "automatic"
                    for row in db.execute("PRAGMA table_info(documents)")
                ):
                    db.execute(
                        "ALTER TABLE documents ADD COLUMN automatic INTEGER NOT NULL DEFAULT 0"
                    )
                if op == "search":
                    return _search(db, payload)
                if op != "list":
                    items = payload.get("docs") if op == "save" else [payload]
                    if not isinstance(items, list) or not items:
                        raise ValueError("documents required")
                    seen = set()
                    for item in items:
                        _mutate(db, op, item, seen)
                rows = db.execute(
                    "SELECT name,revision,previous IS NOT NULL,chat,automatic FROM documents ORDER BY id"
                )
                return {
                    "docs": [
                        dict(
                            name=n,
                            revision=r,
                            undo=bool(u),
                            chat=bool(c),
                            automatic=bool(a),
                            all_interfaces=a == 2,
                        )
                        for n, r, u, c, a in rows
                    ]
                }
        except sqlite3.Error as exc:
            raise RuntimeError("library database unavailable") from exc
