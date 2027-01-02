"""Moving files across the extension boundary (platform milestone M3b).

An extension runs in another process, usually as another user, so a file cannot
simply be "passed": the other side may not even be able to open it. Files cross
only as **copies made by the Core**, and the Core never trusts a path it was given:

* **Inbound** (a user sent a photo, a voice note, a document): the extension saves
  the file under *its own data directory* and names it in ``interfaces.inbound``.
  The Core checks that the path really is inside that directory (no ``..``, no
  symlink that leads out, a regular file, the right owner), copies it into a
  directory the Core owns, and only then lets the message chain see the *copy*.
  The extension therefore cannot make the Core read ``.env`` or any other file by
  naming it, and its files are not needed again once the call returns.
* **Outbound** (the model attaches a file to a reply): the path comes from the
  model, so it is first checked by the Core's own sandbox rule
  (``core.outbound_file_utils.resolve_safe_outbound_path``: allowed roots, no
  credential files). The Core then copies the file into the extension's data
  directory (readable by that extension only), hands over the copy, and **deletes
  it as soon as the extension's delivery call returns**.

Limits apply to every transfer: a number of files per message and, for what comes in,
**one storage quota shared by every extension** (``MEDIA_STORAGE_QUOTA_MB``, 500 MB by
default) instead of a limit per file. When a new file does not fit,
the copies used least recently are removed to make room (a copy is never dropped for its
age alone; reading it again counts as use, see :meth:`MediaBridge.touch`). Only a file larger than the whole quota is
refused (:class:`MediaTooLarge`), so the synth can tell the person, who may raise it.

The file system calls are blocking and may copy tens of megabytes, so every public
method runs them in a worker thread. This module imports nothing from the Core: the
sandbox rule and the MIME helpers are passed in.
"""

from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import secrets
import shutil
import stat
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.audio_info import duration_seconds, waveform
from core.extensions.gateway import extension_slug
from core.extensions.sandbox import prepare_data_dir

#: ``(kind, mime)`` for a path; kind is image/video/audio/document.
Classifier = Callable[[Path], tuple[str, str]]
#: The Core's outbound sandbox rule: ``(path, None)`` or ``(None, reason)``.
OutboundResolver = Callable[[str], tuple[Path | None, str | None]]

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_MIME_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*$")
_CHUNK = 1024 * 1024
_O_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NONBLOCK", 0)
)


class MediaError(Exception):
    """An attachment was refused. ``reason`` is safe to show to the extension."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MediaTooLarge(MediaError):
    """An inbound file is larger than the whole media storage quota."""

    def __init__(self, filename: str, size: int, quota: int) -> None:
        super().__init__(f"the file is larger than the media storage ({quota} bytes)")
        self.filename = filename
        self.size = size
        self.quota = quota


@dataclass(frozen=True)
class MediaLimits:
    max_file_bytes: int = 25 * 1024 * 1024
    max_files: int = 8
    max_total_bytes: int = 50 * 1024 * 1024
    #: What every extension together may keep of inbound copies. A file bigger than this
    #: is refused; a smaller one that does not fit pushes the oldest copies out.
    inbound_quota_bytes: int = 500 * 1024 * 1024
    max_name_length: int = 100
    #: Staged outbound copies left behind (crash) are removed after this.
    outbox_ttl_seconds: float = 3600.0


def safe_name(raw: object, *, limit: int = 100, default: str = "attachment") -> str:
    """A file name that is safe to create: letters, digits, ``._-``; never a path."""
    text = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _SAFE_NAME.sub("_", text).strip("._")
    if not cleaned:
        return default
    if len(cleaned) > limit:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            cleaned = stem[: limit - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:limit]
    return cleaned


def _inside(root: Path, path: Path) -> bool:
    return root == path or root in path.parents


def open_inside(root: Path, raw: str, *, owner_uid: int | None) -> tuple[int, int]:
    """Open ``raw`` for reading **only if** it is a regular file inside ``root``.

    Returns ``(file descriptor, size)``; the caller closes the descriptor. Raises
    :class:`MediaError` otherwise. Never follows a symlink on the last component,
    resolves the path before the check, and re-checks the file that was actually
    opened (Linux: through ``/proc/self/fd``), so a path swapped for a symlink
    between the check and the open cannot lead out of ``root``.
    """
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise MediaError("invalid path")
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise MediaError("the path must be absolute")
    real_root = Path(os.path.realpath(root))
    real = Path(os.path.realpath(candidate))
    if not _inside(real_root, real) or real == real_root:
        raise MediaError("the file is outside the extension's data directory")
    try:
        fd = os.open(real, _O_FLAGS)
    except FileNotFoundError:
        raise MediaError("the file does not exist") from None
    except OSError:
        raise MediaError("the file cannot be opened") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise MediaError("not a regular file")
        if owner_uid is not None and info.st_uid != owner_uid:
            raise MediaError("the file is not owned by the extension")
        if sys.platform.startswith("linux"):
            try:
                actual = Path(os.readlink(f"/proc/self/fd/{fd}"))
            except OSError:
                actual = real
            if not _inside(real_root, Path(os.path.realpath(actual))):
                raise MediaError("the file is outside the extension's data directory")
        return fd, info.st_size
    except BaseException:
        os.close(fd)
        raise


@dataclass
class StagedMedia:
    """Outbound files copied for one delivery. Call :meth:`cleanup` when done."""

    directory: Path | None
    items: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[tuple[str, str]] = field(default_factory=list)

    def cleanup(self) -> None:
        if self.directory is not None:
            shutil.rmtree(self.directory, ignore_errors=True)
            self.directory = None


class MediaBridge:
    """Copies files across the extension boundary, with every check in the Core."""

    def __init__(
        self,
        *,
        data_dir: Callable[[str], Path],
        uid: Callable[[str], int | None],
        inbound_root: Path,
        resolve_outbound: OutboundResolver,
        classify: Classifier | None = None,
        limits: MediaLimits | None = None,
        clock: Callable[[], float] = time.time,
        quota: Callable[[], int] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._uid = uid
        self._inbound_root = inbound_root
        self._resolve_outbound = resolve_outbound
        self._classify = classify or _default_classify
        self.limits = limits or MediaLimits()
        self._clock = clock
        self._quota_provider = quota
        self._used: dict[str, int] = {}

    # ------------------------------------------------------------- inbound

    def quota_bytes(self) -> int:
        """The media storage quota now (the setting may change while running)."""
        if self._quota_provider is not None:
            try:
                value = int(self._quota_provider())
                if value >= 0:  # 0: no file is accepted
                    return value
            except Exception:  # noqa: BLE001 - a broken setting must not stop uploads
                pass
        return self.limits.inbound_quota_bytes

    def _inbound_dir(self, extension_id: str) -> Path:
        return self._inbound_root / extension_slug(extension_id)

    def _used_bytes(self, extension_id: str = "") -> int:
        """What every extension's inbound copies take together (``extension_id`` is
        kept for the callers that already pass it: the quota is shared)."""
        if "*" not in self._used:
            total = 0
            for path in self._inbound_root.rglob("*"):
                try:
                    if path.is_file() and not path.is_symlink():
                        total += path.stat().st_size
                except OSError:
                    continue
            self._used["*"] = total
        return self._used["*"]

    def _make_room(self, needed: int, quota: int, keep: set[str]) -> None:
        """Remove the oldest inbound copies until ``needed`` bytes fit in the quota.
        The copies of the message being imported (``keep``) are never touched."""
        used = self._used_bytes()
        if used + needed <= quota:
            return
        found: list[tuple[float, int, Path]] = []
        for path in self._inbound_root.rglob("*"):
            try:
                if path.is_file() and not path.is_symlink() and str(path) not in keep:
                    stat_result = path.stat()
                    found.append((stat_result.st_mtime, stat_result.st_size, path))
            except OSError:
                continue
        for _mtime, size, path in sorted(found):
            if used + needed <= quota:
                break
            try:
                path.unlink()
            except OSError:
                continue
            used -= size
        self._used["*"] = max(0, used)

    def _import_one(
        self, extension_id: str, item: Mapping[str, Any], keep: set[str]
    ) -> dict[str, Any]:
        data_dir = self._data_dir(extension_id)
        fd, size = open_inside(
            data_dir, item.get("path", ""), owner_uid=self._uid(extension_id)
        )
        limits = self.limits
        quota = self.quota_bytes()
        try:
            name = safe_name(
                item.get("filename") or Path(str(item.get("path", ""))).name,
                limit=limits.max_name_length,
            )
            if size > quota:
                raise MediaTooLarge(name, size, quota)
            self._make_room(size, quota, keep)
            if self._used_bytes() + size > quota:
                # this message's other files already take the room
                raise MediaTooLarge(name, size, quota)
            day = time.strftime("%Y%m%d", time.gmtime(self._clock()))
            directory = self._inbound_dir(extension_id) / day
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
            dest = (
                directory / f"{int(self._clock() * 1000)}_{secrets.token_hex(4)}_{name}"
            )
            copied = 0
            with (
                os.fdopen(fd, "rb", closefd=False) as source,
                open(dest, "xb") as target,
            ):
                os.chmod(dest, 0o600)
                while True:
                    chunk = source.read(_CHUNK)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > quota:  # size on disk can change under us
                        target.close()
                        dest.unlink(missing_ok=True)
                        raise MediaTooLarge(name, copied, quota)
                    target.write(chunk)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        self._used["*"] = self._used_bytes() + copied
        declared = str(item.get("mime_type") or "").lower()
        mime = (
            declared
            if _MIME_RE.match(declared)
            else (mimetypes.guess_type(name)[0] or "application/octet-stream")
        )
        return {"path": str(dest), "mime_type": mime, "filename": name, "size": copied}

    def _import_all(
        self, extension_id: str, items: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        if len(items) > self.limits.max_files:
            raise MediaError(f"at most {self.limits.max_files} attachments per message")
        imported: list[dict[str, Any]] = []
        try:
            for item in items:
                if not isinstance(item, Mapping):
                    raise MediaError("each attachment must be an object")
                result = self._import_one(
                    extension_id, item, {done["path"] for done in imported}
                )
                imported.append(result)
        except BaseException:
            for done in imported:  # all or nothing
                Path(done["path"]).unlink(missing_ok=True)
                self._used["*"] = max(0, self._used.get("*", 0) - done["size"])
            raise
        return imported

    async def import_inbound(
        self, extension_id: str, items: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """Validate and copy inbound attachments. All of them, or none.

        Returns ``{"path", "mime_type", "filename", "size"}`` per file, with ``path``
        pointing at the Core's own copy. Raises :class:`MediaError`.
        """
        return await asyncio.to_thread(self._import_all, extension_id, list(items))

    def _take(self, extension_id: str, raw: str) -> bytes:
        data_dir = self._data_dir(extension_id)
        fd, size = open_inside(data_dir, raw, owner_uid=self._uid(extension_id))
        try:
            if size > self.limits.max_file_bytes:
                raise MediaError(
                    f"the file is larger than {self.limits.max_file_bytes} bytes"
                )
            with os.fdopen(fd, "rb", closefd=False) as source:
                data = source.read(self.limits.max_file_bytes + 1)
            if len(data) > self.limits.max_file_bytes:
                raise MediaError("the file grew while it was read")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(os.path.realpath(raw))
        except OSError:
            pass
        return data

    async def take_inbound(self, extension_id: str, raw_path: str) -> bytes:
        """Read a file the extension made in its own data directory, then delete it.

        For a result that is **consumed** (a synthesised voice handed back to the Core),
        so no copy is kept and no inbound quota is used. The same checks as an
        attachment: inside the data directory, a regular file, the right owner, a size
        limit. Raises :class:`MediaError`.
        """
        return await asyncio.to_thread(self._take, extension_id, raw_path)

    # ------------------------------------------------------------ outbound

    def _stage(
        self,
        extension_id: str,
        raw_paths: Sequence[str],
        trusted: bool = False,
        as_input: bool = False,
    ) -> StagedMedia:
        limits = self.limits
        # A file handed to an action to be read (in parts, by the action) is not an
        # attachment going to a chat: the per-file and per-message caps of a chat
        # delivery do not apply to it, only the media storage quota does.
        max_file_bytes = (
            limits.inbound_quota_bytes if as_input else limits.max_file_bytes
        )
        max_total_bytes = (
            limits.inbound_quota_bytes if as_input else limits.max_total_bytes
        )
        staged = StagedMedia(directory=None)
        sources: list[tuple[Path, str]] = []
        for raw in list(raw_paths)[: max(limits.max_files, 0)]:
            if trusted:
                # A file the Core itself made (a synthesised voice, a call tone): it
                # is not model-chosen, so the model's sandbox rule does not apply.
                candidate = Path(str(raw))
                resolved, reason = (
                    (candidate, None)
                    if candidate.is_file() and not candidate.is_symlink()
                    else (None, "not a regular file")
                )
            else:
                resolved, reason = self._resolve_outbound(str(raw))
            if resolved is None:
                staged.rejected.append((str(raw)[:200], reason or "refused"))
                continue
            sources.append((resolved, str(raw)))
        for raw in list(raw_paths)[max(limits.max_files, 0) :]:
            staged.rejected.append((str(raw)[:200], "too many attachments"))
        if not sources:
            return staged
        data_dir = self._data_dir(extension_id)
        uid = self._uid(extension_id)
        prepare_data_dir(data_dir, uid)
        outbox = data_dir / "outbox"
        outbox.mkdir(exist_ok=True)
        directory = outbox / secrets.token_hex(8)
        directory.mkdir(mode=0o700)
        staged.directory = directory
        total = 0
        try:
            if uid is not None:
                os.chown(outbox, uid, uid)
                os.chown(directory, uid, uid)
            for index, (source, raw) in enumerate(sources):
                size = source.stat().st_size
                if size > max_file_bytes:
                    staged.rejected.append((raw[:200], "file too large"))
                    continue
                if total + size > max_total_bytes:
                    staged.rejected.append(
                        (raw[:200], "attachments too large in total")
                    )
                    continue
                name = safe_name(source.name, limit=limits.max_name_length)
                dest = directory / f"{index}_{name}"
                shutil.copyfile(source, dest)
                os.chmod(dest, 0o600)
                if uid is not None:
                    os.chown(dest, uid, uid)
                total += size
                kind, mime = self._classify(source)
                item: dict[str, Any] = {
                    "path": str(dest),
                    "name": name,
                    "mime_type": mime,
                    "kind": kind,
                    "size": size,
                }
                if kind == "audio":
                    # A voice message needs its length (Telegram shows it before the
                    # download, Discord and Matrix want it); the Core tells it once.
                    length = duration_seconds(source)
                    if length is not None:
                        item["duration"] = length
                        bars = waveform(source)
                        if bars:
                            item["waveform"] = bars
                staged.items.append(item)
        except BaseException:
            staged.cleanup()
            raise
        return staged

    async def stage_outbound(
        self, extension_id: str, raw_paths: Sequence[str]
    ) -> StagedMedia:
        """Copy files the model wants to send into the extension's data directory.

        Paths the Core's sandbox refuses are returned in ``rejected`` with the
        reason; the rest are in ``items``. The caller must call
        :meth:`StagedMedia.cleanup` when the delivery has returned.
        """
        return await asyncio.to_thread(self._stage, extension_id, list(raw_paths))

    async def stage_input(
        self, extension_id: str, raw_paths: Sequence[str]
    ) -> StagedMedia:
        """Copy the files the model names as the **input** of an action.

        Same sandbox rule as :meth:`stage_outbound` (the model chose the path), but the
        size limit is the media storage quota, not the cap of a chat attachment: a long
        document is read by the action in parts, so it must reach it whole.
        """
        return await asyncio.to_thread(
            self._stage, extension_id, list(raw_paths), False, True
        )

    async def stage_core_files(
        self,
        extension_id: str,
        raw_paths: Sequence[str],
        *,
        as_input: bool = False,
    ) -> StagedMedia:
        """Like :meth:`stage_outbound`, for files the **Core** produced.

        The caller passes only paths the Core made itself (never a path the model or an
        extension named), so the outbound sandbox rule is not applied; size limits
        and the private staging directory are.

        ``as_input`` is for a file the extension is to *read* (audio to transcribe, an
        image to describe), not an attachment for a chat: only the media storage quota
        bounds it, not the per-file chat cap (a 20 minute recording is ~40 MB of WAV).
        """
        return await asyncio.to_thread(
            self._stage, extension_id, list(raw_paths), True, as_input
        )

    # ---------------------------------------------------------------- upkeep

    def _prune(self, extension_ids: Sequence[str]) -> dict[str, int]:
        now = self._clock()
        removed = {"inbound": 0, "outbox": 0}
        # Inbound copies are never expired by age: only the quota removes them, least
        # recently used first (see ``_make_room``), so a file stays until space is needed.
        for extension_id in extension_ids:
            outbox = self._data_dir(extension_id) / "outbox"
            if not outbox.is_dir():
                continue
            for child in outbox.iterdir():
                try:
                    if now - child.stat().st_mtime > self.limits.outbox_ttl_seconds:
                        shutil.rmtree(child, ignore_errors=True)
                        removed["outbox"] += 1
                except OSError:
                    continue
        self._used.clear()
        return removed

    @staticmethod
    def touch(path: str | os.PathLike[str]) -> None:
        """Mark an inbound copy as used now, so quota eviction keeps it longer.

        Eviction orders copies by modification time, which an explicit ``utime`` keeps
        meaningful on file systems mounted ``noatime``/``relatime``. Fail-safe.
        """
        try:
            os.utime(path, None)
        except OSError:
            pass

    async def prune(self, extension_ids: Sequence[str] = ()) -> dict[str, int]:
        """Remove staged files a crash left behind (inbound copies leave only by quota)."""
        return await asyncio.to_thread(self._prune, list(extension_ids))


def _default_classify(path: Path) -> tuple[str, str]:
    mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    for prefix, kind in (("image/", "image"), ("video/", "video"), ("audio/", "audio")):
        if mime.startswith(prefix):
            return kind, mime
    return "document", mime
