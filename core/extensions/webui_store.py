"""The extension Store in the WebUI (Plugins > Store).

The same installer as the command line, behind the WebUI token. Every route does its
blocking work (disk, network) off the event loop and answers ``{"ok": bool, ...}`` with
one-line errors; nothing from a repository is ever put in the page as HTML (the Core's
script builds the page with ``textContent``).

After a change the running extension is stopped, replaced and started again, so the
Store takes effect without restarting SyntH.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.extensions.repo import index as repo_index
from core.extensions.repo import progress as repo_progress
from core.extensions.repo.config import ConfigError, Repository
from core.extensions.repo.installer import InstallError, Installer, UntrustedRepository
from core.extensions.repo.modio import MODIO_LOCATION, MODIO_NAME
from core.extensions.repo.transports import github_shorthand, guess_kind
from core.extensions.runtime import ExtensionRuntime
from core.logging_utils import log_info, log_warning

ROUTE = "/api/extensions/store"
SCRIPT_NAME = "extension_store"
SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "res"
    / "synth_webui"
    / "js"
    / "extension_store.js"
)


#: What :func:`mount` was given, so the Plugins list can say what is installed and what is
#: still waiting for a permission without the Store's routes being called.
_MOUNTED: tuple[Installer, Callable[[], ExtensionRuntime | None]] | None = None


#: What the supervisor's state is called on the extension's card, and the LED it gets.
_STATE_WORDS: dict[str, tuple[str, str]] = {
    "starting": ("Booting", "orange"),
    "backoff": ("Restarting", "orange"),
    "stopping": ("Stopping", "orange"),
    "running": ("Running", "green"),
    "failed": ("Failed", "red"),
    "finished": ("Finished", "grey"),
    "stopped": ("Stopped", "grey"),
}


#: Extensions whose background start is under way: shown as Booting even before the
#: supervisor knows them (the first moments of an install).
_STARTING: set[str] = set()


def state_words(enabled: bool, ungranted: list[str], state: str) -> tuple[str, str]:
    """``(label, led)`` of an installed extension, whether or not its process runs: an
    extension that is installed is always listed, with where it is in starting."""
    if not enabled:
        return "Off", "grey"
    if ungranted:
        return "Waiting for permissions", "red"
    return _STATE_WORDS.get(state, ("Not started", "grey"))


def installed_overview() -> dict[str, dict[str, Any]]:
    """Every installed extension that is not a skin pack, as the Plugins list needs it:
    ``{id: {name, description, version, enabled, interfaces, ungranted, state, error, guide}}``.

    ``ungranted`` is what the manifest declares and nobody granted (a new version asking for
    more, or an install whose permissions were declined): nothing of that works until the
    person acts, so the list shows it like an available update. ``state`` and ``error`` are the
    supervisor's, so an extension that never started is still listed, with the reason.
    """
    if _MOUNTED is None:
        return {}
    installer, runtime = _MOUNTED
    try:
        manifests = installer._installed_manifests()  # noqa: SLF001
        records = installer.state.load().extensions
    except Exception:  # noqa: BLE001 - an unreadable state is an empty list
        return {}
    live = runtime()
    status: dict[str, dict[str, object]] = {}
    if live is not None:
        try:
            status = live.supervisor.status()
        except Exception:  # noqa: BLE001
            status = {}
    found: dict[str, dict[str, Any]] = {}
    for ext_id, manifest in manifests.items():
        if manifest.kind == "skins":
            continue
        try:
            given = installer.grants.granted(ext_id)
        except Exception:  # noqa: BLE001
            given = frozenset()
        record = records.get(ext_id)
        running = status.get(ext_id, {})
        enabled = bool(record.enabled) if record else True
        missing = [c for c in manifest.permissions.capabilities if c not in given]
        process_state = str(running.get("state") or "")
        if not process_state and ext_id in _STARTING:
            process_state = "starting"
        label, led = state_words(enabled, missing, process_state)
        found[ext_id] = {
            "state_label": label,
            "led": led,
            "name": manifest.name or ext_id,
            "description": manifest.description or "",
            "authors": list(manifest.authors),
            "enabled": bool(record.enabled) if record else True,
            "version": record.version if record else manifest.version,
            "interfaces": bool(manifest.provides.interfaces),
            "vessels": bool(manifest.provides.vessels),
            "ungranted": [
                c for c in manifest.permissions.capabilities if c not in given
            ],
            "state": str(running.get("state") or ""),
            "error": str(running.get("last_error") or ""),
            "guide": _read_guide(installer.install_dir(ext_id)),
        }
    return found


def _read_guide(directory: Path) -> str:
    """The extension's own ``guide.md`` (empty when it ships none), shown at the bottom of
    its page."""
    try:
        return (directory / "guide.md").read_text(encoding="utf-8")
    except OSError:
        return ""


#: What each capability lets an extension do, in words for the permissions list.
CAPABILITY_TEXT: dict[str, str] = {
    "log": "Write to the SyntH log.",
    "config": "Read and keep its own settings.",
    "storage": "Keep its own data in the SyntH database.",
    "stats": "Publish its own statistics.",
    "stats.read": "Read the statistics of SyntH and of the other extensions.",
    "core.info": "Read basic information about SyntH (name, version).",
    "interfaces.register": "Appear as a chat interface of its own.",
    "interfaces.inbound": "Hand messages it receives to SyntH to answer.",
    "chats.deliver": "Deliver messages and files to chats.",
    "turns.request": "Ask SyntH for a reply to a text.",
    "actions.provide": "Give SyntH actions it can use.",
    "recon.contribute": "Add what it knows to what SyntH is told before a turn.",
    "calls": "Take part in voice and video calls.",
    "voice.play": "Make the avatar speak.",
    "voice.synthesize": "Turn text into speech.",
    "voice.transcribe": "Turn speech into text.",
    "live.provider": "Provide a live voice conversation engine.",
    "avatar": "Show and move the avatar.",
    "karada.presence": "Tell SyntH who is present.",
    "karada.subscribe": "Follow what the avatar is doing.",
    "endpoints.manage": "Add and keep its own model endpoints up to date.",
    "endpoints.protocol": "Teach SyntH a new way to talk to a model.",
    "goals.manage": "Keep SyntH's goals inside a world.",
    "bases.manage": "Keep SyntH's bases inside a world.",
    "quests.manage": "Keep SyntH's quests inside a world.",
    "vessel.connector": "Connect SyntH to a game or virtual world.",
    "extensions.list": "See which extensions are installed.",
    "time.house_zone": "Read the house time zone.",
    "turn.read_text": "Read message text and replies in turn hooks, including private chats.",
    "legacy.read": "Read old settings of the plugin it replaces (only the keys it names).",
    "ui.panel": "Show a panel in the WebUI.",
    "commands.register": "Add slash commands (e.g. /diary) that only you, the operator, can run.",
    "ui.renderer": "Draw the avatar inside the chat page (it runs as part of the WebUI).",
    "web.routes": "Answer web requests of its own.",
    "web.static": "Serve its own web pages.",
    "web.ws": "Open web sockets of its own.",
    "web.origin": "Be opened from its own web address.",
}


def _text(body: dict[str, Any], key: str) -> str:
    value = body.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def _public_repo(repo: Repository) -> dict[str, Any]:
    data = asdict(repo)
    data.pop("token", None)
    data["has_token"] = bool(repo.token)
    data["fingerprint"] = (
        repo_index.key_fingerprint(repo.public_key)[:16] if repo.public_key else ""
    )
    data.pop("public_key", None)
    return data


def build_router(
    installer: Installer, runtime: Callable[[], ExtensionRuntime | None]
) -> APIRouter:
    from core import webui_auth

    global _MOUNTED
    _MOUNTED = (
        installer,
        runtime,
    )  # what the Plugins list asks about (installed_overview)
    router = APIRouter()

    def denied() -> JSONResponse:
        return JSONResponse({"detail": "Invalid or missing API token"}, status_code=401)

    async def body_of(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - a bad body is empty
            return {}
        return body if isinstance(body, dict) else {}

    def _ungranted(ext_id: str) -> list[str]:
        """The capabilities ``ext_id`` declares that have not been granted."""
        try:
            given = installer.grants.granted(ext_id)
            return [
                c for c in installer.requested_capabilities(ext_id) if c not in given
            ]
        except Exception:  # noqa: BLE001 - no manifest to read: nothing to ask
            return []

    #: Activations running in the background (one per extension), kept so they are not
    #: collected half way and so a later switch off or removal can end them first.
    pending: dict[str, asyncio.Future[Any]] = {}

    async def settle(ext_id: str) -> None:
        """End the background start of ``ext_id``, if one is still going."""
        task = pending.pop(ext_id, None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def reload_soon(ext_id: str) -> str:
        """Start (or restart) an extension without making the person wait for it.

        An extension can take a minute to come up (its libraries, a game bridge); the page
        must not hold the install until then. It shows as Booting in the Installed list, and
        the list is read again while it starts."""
        live = runtime()
        if live is None:
            return "the extension runtime is not running: it will start with SyntH"

        async def go() -> None:
            _STARTING.add(ext_id)
            try:
                outcome = await live.activate(ext_id)
                if outcome != "started":
                    log_info(f"[extensions] {ext_id}: not started: {outcome}")
            except Exception as exc:  # noqa: BLE001 - a failed start is its state, not a crash
                log_warning(f"[extensions] {ext_id}: could not start: {exc}")
            finally:
                _STARTING.discard(ext_id)

        previous = pending.pop(ext_id, None)
        if previous is not None and not previous.done():
            previous.cancel()
        _STARTING.add(ext_id)  # from this moment, not from when the task first runs
        task = asyncio.ensure_future(go())
        pending[ext_id] = task
        task.add_done_callback(
            lambda done, key=ext_id: (
                pending.pop(key, None) if pending.get(key) is done else None
            )
        )
        # A switched-off extension is only refreshed (its manifest), not started.
        return "starting" if live.installed.is_enabled(ext_id) else "it is switched off"

    async def reload(ext_id: str, *, gone: bool = False) -> str:
        await settle(ext_id)
        live = runtime()
        if live is None:
            return "the extension runtime is not running: it will start with SyntH"
        if gone:
            await live.deactivate(ext_id)
            return "stopped"
        return await live.activate(ext_id)

    @router.get(ROUTE)
    async def overview(request: Request, refresh: bool = False) -> Any:
        if not webui_auth.request_authorized(request):
            return denied()
        # The repositories are a local list: they are always there to be shown, added to
        # and removed, whatever a repository's index (a network read) does.
        try:
            rows, problems = await asyncio.to_thread(installer.rows, refresh=refresh)
        except Exception as exc:  # noqa: BLE001 - an unreadable catalog is a message
            rows, problems = (
                [],
                [f"the catalog could not be read: {type(exc).__name__}: {exc}"],
            )
        try:
            state_count = len(installer.state.load().extensions)
        except Exception:  # noqa: BLE001
            state_count = 0
        try:
            repositories = [_public_repo(r) for r in installer.repos.load()]
        except Exception as exc:  # noqa: BLE001 - a damaged list is a message, not a 500
            repositories = []
            problems = [
                *problems,
                f"the list of repositories could not be read: {type(exc).__name__}: {exc}",
            ]
        return {
            "extensions": [asdict(r) for r in rows],
            "repositories": repositories,
            "problems": problems,
            "installed_count": state_count,
        }

    async def act(request: Request, work: Callable[[dict[str, Any]], Any]) -> Any:
        if not webui_auth.request_authorized(request):
            return denied()
        body = await body_of(request)
        try:
            return {"ok": True, **(await asyncio.to_thread(work, body))}
        except UntrustedRepository as exc:
            return {"ok": False, "needs_confirmation": True, "error": str(exc)}
        except (InstallError, ConfigError) as exc:
            return {"ok": False, "error": str(exc)}
        except OSError as exc:
            # A file that could not be replaced or removed: said, not a bare HTTP 500.
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @router.post(f"{ROUTE}/install")
    async def install(request: Request) -> Any:
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            ext_id = _text(body, "id")
            holder["id"] = ext_id
            result = installer.install(
                ext_id,
                version=_text(body, "version") or None,
                repo=_text(body, "repo") or None,
                allow_untrusted=body.get("confirm_untrusted") is True,
            )
            granted: list[str] = []
            if body.get("grant") is True:
                for line in result.installed:
                    granted += installer.grant(line.split()[0])
            holder["ids"] = " ".join(line.split()[0] for line in result.installed)
            return {
                "installed": result.installed,
                "warnings": result.warnings,
                "requested": list(installer.requested_capabilities(ext_id)),
                "granted": granted,
            }

        reply = await act(request, work)
        if isinstance(reply, dict) and reply.get("ok"):
            reply["runtime"] = {
                i: reload_soon(i) for i in holder.get("ids", "").split()
            }
        return reply

    @router.post(f"{ROUTE}/update")
    async def update(request: Request) -> Any:
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            ext_id = _text(body, "id")
            holder["id"] = ext_id
            before = installer.state.load().extensions.get(ext_id)
            result = installer.update(
                ext_id, allow_untrusted=body.get("confirm_untrusted") is True
            )
            after = installer.state.load().extensions.get(ext_id)
            return {
                # What the page says: nothing changed (``from == to``) is not "updated".
                "from": before.version if before else "",
                "to": after.version if after else "",
                "installed": result.installed,
                "warnings": result.warnings,
                # What the new version declares and nobody granted yet: a window or a route
                # it did not have before answers 404 until the person grants it.
                "requested": _ungranted(ext_id),
                "granted": [],
            }

        reply = await act(request, work)
        if isinstance(reply, dict) and reply.get("ok") and reply.get("installed"):
            reply["runtime"] = reload_soon(holder["id"])
        return reply

    @router.get(f"{ROUTE}/icon/{{publisher}}/{{name}}")
    async def icon(publisher: str, name: str) -> Any:
        """The icon of an installed extension (its ``icon.svg``, ``icon.png`` or ``icon.webp``), behind the
        WebUI's own gate like every plugin icon; one that is not installed has none yet."""
        from fastapi.responses import FileResponse

        ext_id = f"{publisher}/{name}"
        try:
            base = installer.install_dir(ext_id)
        except Exception:  # noqa: BLE001 - not a valid id
            return JSONResponse({"detail": "Not found"}, status_code=404)
        for filename, media in (
            ("icon.svg", "image/svg+xml"),
            ("icon.png", "image/png"),
            ("icon.webp", "image/webp"),
        ):
            path = base / filename
            if path.is_file() and not path.is_symlink():
                return FileResponse(path, media_type=media)
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @router.get(f"{ROUTE}/screenshot/{{publisher}}/{{name}}/{{number}}")
    async def screenshot(publisher: str, name: str, number: int) -> Any:
        """Picture ``number`` of an extension: from its own package when it is installed,
        else from its repository (checked against the signed index). Behind the WebUI's own
        gate like the icons (an ``<img>`` cannot send a token header)."""
        from fastapi.responses import Response

        ext_id = f"{publisher}/{name}"
        try:
            found = await asyncio.to_thread(installer.screenshot, ext_id, number)
        except Exception:  # noqa: BLE001 - an unreadable repository is "no picture"
            found = None
        if found is None:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        data, media = found
        return Response(
            content=data,
            media_type=media,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @router.get(f"{ROUTE}/progress")
    async def operation_progress(request: Request) -> Any:
        """How far the installs and updates that are running have got:
        ``{"operations": {id: {"percent": n, "phase": text}}}``."""
        if not webui_auth.request_authorized(request):
            return denied()
        return {"operations": repo_progress.snapshot()}

    @router.get(f"{ROUTE}/updates")
    async def updates(request: Request, refresh: bool = False) -> Any:
        """What has a newer version in a repository: ``[{id, installed, available}]``."""
        if not webui_auth.request_authorized(request):
            return denied()
        try:
            found = await asyncio.to_thread(installer.updates, refresh=refresh)
            problem = ""
        except Exception as exc:  # noqa: BLE001 - an unreachable repository is a message
            found, problem = [], f"{type(exc).__name__}: {exc}"
        return {
            "updates": [
                {"id": i, "installed": have, "available": new} for i, have, new in found
            ],
            "problem": problem,
            # Permissions still to be granted, for the marker next to the update arrow.
            "ungranted": {
                ext_id: info["ungranted"]
                for ext_id, info in installed_overview().items()
                if info["ungranted"]
            },
        }

    @router.post(f"{ROUTE}/update-all")
    async def update_all(request: Request) -> Any:
        """Update every extension that has a newer version (or only the listed ``ids``). One that fails (or comes from a
        repository that needs a confirmation) does not stop the others."""
        if not webui_auth.request_authorized(request):
            return denied()
        # ``ids`` limits it to what a list shows (the Skins catalog updates skins only).
        wanted = (await body_of(request)).get("ids")
        only = (
            {i for i in wanted if isinstance(i, str)}
            if isinstance(wanted, list)
            else None
        )

        def work() -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            for ext_id, have, new in installer.updates():
                if only is not None and ext_id not in only:
                    continue
                try:
                    done = installer.update(ext_id)
                    results.append(
                        {
                            "id": ext_id,
                            "requested": _ungranted(ext_id),
                            "ok": True,
                            "from": have,
                            "to": new,
                            "installed": done.installed,
                        }
                    )
                except UntrustedRepository as exc:
                    results.append(
                        {
                            "id": ext_id,
                            "ok": False,
                            "needs_confirmation": True,
                            "error": str(exc),
                        }
                    )
                except (InstallError, ConfigError) as exc:
                    results.append({"id": ext_id, "ok": False, "error": str(exc)})
            return results

        try:
            results = await asyncio.to_thread(work)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "results": []}
        for entry in results:
            if entry["ok"]:
                entry["runtime"] = reload_soon(entry["id"])
        return {
            "ok": all(r["ok"] for r in results),
            "updated": sum(1 for r in results if r["ok"]),
            "results": results,
        }

    @router.post(f"{ROUTE}/rollback")
    async def rollback(request: Request) -> Any:
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            holder["id"] = _text(body, "id")
            return {"version": installer.rollback(holder["id"])}

        reply = await act(request, work)
        if isinstance(reply, dict) and reply.get("ok"):
            reply["runtime"] = await reload(holder["id"])
        return reply

    @router.post(f"{ROUTE}/remove")
    async def remove(request: Request) -> Any:
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            holder["id"] = _text(body, "id")
            installer.remove(holder["id"], purge=body.get("purge") is True)
            return {}

        # Stop it first: its files are about to disappear under a running process.
        if webui_auth.request_authorized(request):
            peek = await body_of(request)
            ext_id = _text(peek, "id")
            if ext_id and ext_id in installer.state.load().extensions:
                await reload(ext_id, gone=True)
        reply = await act(request, work)
        if isinstance(reply, dict) and not reply.get("ok") and holder.get("id"):
            await reload(holder["id"])  # the removal was refused: bring it back
        return reply

    for name, enabled in (("enable", True), ("disable", False)):

        def make(on: bool, label: str) -> None:
            @router.post(f"{ROUTE}/{label}")
            async def toggle(request: Request) -> Any:
                holder: dict[str, str] = {}

                def work(body: dict[str, Any]) -> dict[str, Any]:
                    holder["id"] = _text(body, "id")
                    installer.set_enabled(holder["id"], on)
                    return {}

                reply = await act(request, work)
                if isinstance(reply, dict) and reply.get("ok"):
                    if on:
                        reply["runtime"] = await reload(holder["id"])
                    else:
                        await reload(holder["id"], gone=True)
                return reply

        make(enabled, name)

    @router.get(f"{ROUTE}/permissions")
    async def permissions(request: Request, id: str = "") -> Any:
        """What an installed extension declares, each with whether it is granted:
        ``{"permissions": [{"name", "granted", "text"}]}``."""
        if not webui_auth.request_authorized(request):
            return denied()
        try:
            rows = installer.permissions(id)
        except (InstallError, ConfigError) as exc:
            return {"ok": False, "error": str(exc), "permissions": []}
        return {
            "ok": True,
            "permissions": [
                {"name": c, "granted": g, "text": CAPABILITY_TEXT.get(c, "")}
                for c, g in rows
            ],
        }

    @router.post(f"{ROUTE}/permissions")
    async def set_permissions(request: Request) -> Any:
        """Make the listed capabilities exactly what is granted, then restart the extension
        so what it could not do before works now."""
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            holder["id"] = _text(body, "id")
            wanted = body.get("granted")
            if not isinstance(wanted, list) or not all(
                isinstance(c, str) for c in wanted
            ):
                raise ConfigError("granted must be a list of capability names")
            return {"granted": installer.set_permissions(holder["id"], wanted)}

        reply = await act(request, work)
        if isinstance(reply, dict) and reply.get("ok"):
            reply["runtime"] = await reload(holder["id"])
        return reply

    @router.post(f"{ROUTE}/grant")
    async def grant(request: Request) -> Any:
        holder: dict[str, str] = {}

        def work(body: dict[str, Any]) -> dict[str, Any]:
            holder["id"] = _text(body, "id")
            caps = body.get("capabilities")
            wanted = (
                caps
                if isinstance(caps, list) and all(isinstance(c, str) for c in caps)
                else None
            )
            return {"granted": installer.grant(_text(body, "id"), wanted)}

        reply = await act(request, work)
        # What it could not do without the permission starts now, not at the next restart.
        if isinstance(reply, dict) and reply.get("ok"):
            reply["runtime"] = await reload(holder["id"])
        return reply

    @router.post(f"{ROUTE}/repo/add")
    async def repo_add(request: Request) -> Any:
        def work(body: dict[str, Any]) -> dict[str, Any]:
            location = _text(body, "location")
            kind = _text(body, "kind") or guess_kind(location)
            key = _text(body, "key")
            if kind == "github":
                location = github_shorthand(location) or location
            if kind == "modio":
                # The game on mod.io: no address, no key (mod.io signs nothing), and never
                # trusted by default.
                location, key = MODIO_LOCATION, ""
                body = {**body, "name": _text(body, "name") or MODIO_NAME}
            repo = Repository(
                name=_text(body, "name"),
                location=location
                if kind != "local"
                else str(Path(location).expanduser().resolve()),
                kind=kind,
                priority=int(body["priority"])
                if isinstance(body.get("priority"), int)
                else 100,
                public_key=key,
                require_signature=bool(key) and body.get("allow_unsigned") is not True,
                trusted=body.get("trusted") is True,
                # ``tag`` is what a GitHub repository calls it (its release tag).
                branch=_text(body, "branch") or _text(body, "tag"),
            )
            installer.repos.add(repo)
            try:
                index, signed = installer.load_index(repo, refresh=True)
            except InstallError:
                installer.repos.remove(repo.name)
                raise
            return {"packages": len(index.packages), "signed": signed}

        return await act(request, work)

    @router.get(f"{ROUTE}/repo")
    async def repo_details(request: Request, name: str = "") -> Any:
        """One repository in full, with its publisher key as it was pinned (the list shows only
        that it is signed). The access token is never sent, only whether there is one."""
        if not webui_auth.request_authorized(request):
            return denied()
        repo = installer.repos.get(name)
        if repo is None:
            return {"ok": False, "error": "no such repository"}
        return {
            "ok": True,
            "repository": {**_public_repo(repo), "public_key": repo.public_key},
        }

    @router.post(f"{ROUTE}/repo/edit")
    async def repo_edit(request: Request) -> Any:
        def work(body: dict[str, Any]) -> dict[str, Any]:
            name = _text(body, "name")
            old = installer.repos.get(name)
            if old is None:
                raise ConfigError("no such repository")
            key = _text(body, "key")
            location = _text(body, "location") or old.location
            if old.kind == "github":
                location = github_shorthand(location) or location
            elif old.kind == "local":
                location = str(Path(location).expanduser().resolve())
            before = asdict(old)
            installer.repos.update(
                name,
                location=location,
                branch=_text(body, "branch"),
                public_key=key,
                require_signature=bool(key) and body.get("allow_unsigned") is not True,
                trusted=body.get("trusted") is True,
            )
            try:
                index, signed = installer.load_index(
                    installer.repos.get(name) or old, refresh=True
                )
            except InstallError:
                # What was typed does not reach a valid index: the repository stays as it was.
                installer.repos.update(
                    name, **{k: v for k, v in before.items() if k != "name"}
                )
                raise
            return {"packages": len(index.packages), "signed": signed}

        return await act(request, work)

    @router.post(f"{ROUTE}/repo/remove")
    async def repo_remove(request: Request) -> Any:
        def work(body: dict[str, Any]) -> dict[str, Any]:
            if not installer.repos.remove(_text(body, "name")):
                raise ConfigError("no such repository")
            return {}

        return await act(request, work)

    async def settle_all() -> None:
        """End every background start (at shutdown, so none outlives the runtime)."""
        for ext_id in list(pending):
            await settle(ext_id)

    router.settle_all = settle_all  # type: ignore[attr-defined]
    return router


def mount(installer: Installer, runtime: Callable[[], ExtensionRuntime | None]) -> bool:
    """Mount the Store routes and script on the running WebUI. ``False`` if it is not up."""
    try:
        from core.webui import synth_webui_interface
    except Exception:  # noqa: BLE001
        return False
    if synth_webui_interface is None:
        return False
    synth_webui_interface.register_plugin_router(
        build_router(installer, runtime), "extension store"
    )
    synth_webui_interface.register_plugin_js(
        SCRIPT_NAME, SCRIPT_PATH.read_text(encoding="utf-8")
    )
    return True


async def mount_when_ready(
    installer: Installer,
    runtime: Callable[[], ExtensionRuntime | None],
    tries: int = 60,
) -> bool:
    for _ in range(tries):
        if mount(installer, runtime):
            return True
        await asyncio.sleep(2)
    return False
