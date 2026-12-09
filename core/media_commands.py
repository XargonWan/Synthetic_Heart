"""``/vox``, ``/auris``, ``/iris`` and ``/live``: show or switch a media engine.

The four commands mirror ``/cortex``:

* ``/<cmd>``                  -> every registered engine (the active one marked)
* ``/<cmd> <engine>``         -> that engine's models (the current one marked)
* ``/<cmd> <engine> <model>`` -> switch the active engine **and** its model

Each component registers its own command with :func:`register_media_command`, passing the
registry that lists its engines; the Core command registry does not know their names.
Models come from the external-endpoint registry (``available_models``); local engines that
are not external endpoints simply expose no models.
"""

from __future__ import annotations

from typing import Any, Protocol

from core.command_registry import _match_model, register_command


class EngineRegistry(Protocol):
    def get_available_engines(self) -> list[str]: ...


async def _media_endpoint_models(engine_name: str) -> tuple[list[str], str | None]:
    """Return ``(available_models, default_model)`` for an external endpoint.

    Returns ``([], None)`` when *engine_name* is not an external endpoint
    (e.g. a bundled local engine) or on any lookup failure.
    """
    try:
        from core.external_endpoints.registry import get_external_endpoint_registry

        endpoint = await get_external_endpoint_registry().get_endpoint_by_name(
            engine_name
        )
    except Exception:
        return [], None
    if endpoint is None:
        return [], None
    return list(endpoint.available_models or []), endpoint.default_model


async def _media_set_endpoint_model(engine_name: str, model: str) -> None:
    """Persist *model* as the default for external endpoint *engine_name*.

    Silently no-ops when the engine is not an external endpoint.
    """
    try:
        from core.external_endpoints.registry import get_external_endpoint_registry

        registry = get_external_endpoint_registry()
        endpoint = await registry.get_endpoint_by_name(engine_name)
        if endpoint is not None:
            await registry.set_default_model(endpoint.id, model)
    except Exception:
        pass


async def _media_command(
    label: str,
    config_key: str,
    engines: list[str],
    default_engine: str,
    args: tuple,
) -> str:
    """Shared handler for the /vox /auris /iris /live commands.

    Args:
        label:          Human-readable subsystem name for headings.
        config_key:     Config registry key holding the active engine.
        engines:        Registered engine names for this subsystem.
        default_engine: Fallback value if the config key is unset.
        args:           Raw command arguments.
    """
    from core.config import config_registry

    try:
        active = str(
            config_registry.get_value(config_key, default_engine, value_type=str)
        )
    except Exception:
        active = default_engine

    command = label.lower()
    words = [str(a).strip() for a in args]

    # `/<cmd> list` -> every engine with its models (the whole tree in one reply).
    if words and words[0].lower() == "list":
        lines = [f"*{label} engines and models:*"]
        for name in sorted(engines):
            lines.append(f"• `{name}`{' ✅' if name == active else ''}")
            models, current = await _media_endpoint_models(name)
            for model in models:
                lines.append(f"    - `{model}`{' ✅' if model == current else ''}")
        if not engines:
            lines.append("_No engines registered._")
        return "\n".join(lines)

    # No-arg -> list every registered engine, marking the active one.
    if not args:
        lines = [
            f"*Active {label} engine:* `{active}`",
            "",
            f"*Available {label} engines:*",
        ]
        if not engines:
            lines.append("_No engines registered._")
        else:
            for name in sorted(engines):
                marker = " ✅" if name == active else ""
                lines.append(f"• `{name}`{marker}")
        lines.append("")
        lines.append(
            f"To switch: `/{command} <engine>` or `/{command} <engine> <model>` "
            f"(`/{command} list` shows every engine with its models)"
        )
        return "\n".join(lines)

    engine_arg = words[0]
    model_arg = words[1] if len(words) >= 2 else None
    if model_arg is None and "/" in engine_arg and engine_arg not in engines:
        # `<engine>/<model>` in one word; the model may hold a slash itself.
        engine_arg, model_arg = (part.strip() for part in engine_arg.split("/", 1))
        model_arg = model_arg or None

    # Resolve the engine name (exact, else case-insensitive substring).
    if engine_arg in engines:
        engine_name = engine_arg
    else:
        candidates = [e for e in engines if engine_arg.lower() in e.lower()]
        exact = [e for e in candidates if e.lower() == engine_arg.lower()]
        if len(exact) == 1:
            engine_name = exact[0]
        elif len(candidates) == 1:
            engine_name = candidates[0]
        elif len(candidates) > 1:
            hint = "\n".join(f"/{label.lower()} {c}" for c in sorted(candidates))
            return (
                f"❌ Found multiple matching {label} engines for "
                f"'{engine_arg}'. Which one did you mean?\n{hint}"
            )
        else:
            avail = ", ".join(f"`{e}`" for e in sorted(engines)) or "_(none)_"
            return f"❌ {label} engine `{engine_arg}` not found. Available: {avail}"

    models, current_model = await _media_endpoint_models(engine_name)

    # `/<cmd> <engine>` with no model argument.
    if model_arg is None:
        # Engines without selectable models (e.g. bundled local engines like
        # kitten) have nothing to pick, so switch directly instead of showing
        # an empty model list that would otherwise be a dead end.
        if not models:
            try:
                await config_registry.set_value(config_key, engine_name)
            except Exception as exc:
                return f"❌ Failed to switch {label} engine: {exc}"
            return (
                f"✅ {label} engine switched to `{engine_name}`.\n"
                f"_Note: media engines are applied on next use; a restart guarantees a full re-sync._"
            )

        # Engine has selectable models -> list them for the user to choose.
        lines = [f"*Models for `{engine_name}` ({label}):*"]
        for m in models:
            marker = " ✅" if m == current_model else ""
            lines.append(f"• `{m}`{marker}")
        lines.append("")
        lines.append(f"To switch: `/{label.lower()} {engine_name} <model>`")
        return "\n".join(lines)

    # `/<cmd> <engine> <model>` -> switch active engine AND model.
    try:
        model_arg = _match_model(engine_name, models, model_arg, command)
    except ValueError as exc:
        return str(exc)

    try:
        await config_registry.set_value(config_key, engine_name)
    except Exception as exc:
        return f"❌ Failed to switch {label} engine: {exc}"

    await _media_set_endpoint_model(engine_name, model_arg)

    return (
        f"✅ {label} engine switched to `{engine_name}` model `{model_arg}`.\n"
        f"_Note: media engines are applied on next use; a restart guarantees a full re-sync._"
    )


def register_media_command(
    command: str,
    label: str,
    config_key: str,
    registry: EngineRegistry,
    *,
    kind: str,
) -> None:
    """Announce ``/<command>`` for one media subsystem (``kind``: e.g. "TTS" or "vision")."""

    async def handler(*args: Any) -> str:
        return await _media_command(
            label=label,
            config_key=config_key,
            engines=registry.get_available_engines(),
            default_engine="disabled",
            args=args,
        )

    register_command(
        command,
        handler,
        usage=f"/{command} [engine] [model]",
        description=f"Show or switch the active {label} ({kind}) engine and model",
    )
