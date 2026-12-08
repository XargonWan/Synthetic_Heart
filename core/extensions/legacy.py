"""Carry an installation's old plugin settings over to the extensions that replaced them.

Telegram (bot and userbot), Discord, Fluxer and the OpenAI/Ollama API server used to be Core code
whose settings sit in the ``config`` table under their old names (``BOTFATHER_TOKEN``,
``TELEGRAM_*``, ``FLUXER_*``, ``OLLAMA_*``, the ``INTERFACE_ENABLED__*`` flags and the
Telegram login session). The extensions read their own keys, so without this step an
update would leave a working installation silent until someone typed everything again.

The rules, from the operator's brief:

* **What was really used is migrated**: an old component whose *mandatory* settings are
  missing never worked, so there is nothing to carry over and a package that is not a
  default is not fetched for it.
* **What was switched off stays off**: the extension is installed if it is a default but
  turned off.
* **A component that only had its defaults** is judged one by one (the API server ran
  without any setting, so it stays on; an interface without a token has nothing to do).
* **Nothing is overwritten**: a setting the extension already has a non-default value
  for is the operator's newer choice.

The decisions are pure (:func:`decide`); :func:`migrate` applies them through a small
port, so both are tested without a database. Each component runs once (``State.legacy_migrated``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

FALSE_WORDS = frozenset({"false", "0", "no", "off", "disabled"})
TRUE_WORDS = frozenset({"true", "1", "yes", "on", "enabled"})


@dataclass(frozen=True)
class Component:
    """An old in-tree component and the extension that replaces it."""

    extension_id: str
    #: Old config key -> the extension's own key.
    settings: Mapping[str, str]
    #: Old keys that must hold a value for the component to have ever worked.
    required: tuple[str, ...] = ()
    #: Old keys whose stored value means "never chosen" although it is there (a selector
    #: that holds ``Default``): lowercase words, per key. Such a key counts as not set.
    unset_values: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: Old flags; any of them false means the operator switched it off.
    enabled_keys: tuple[str, ...] = ()
    #: Old flags that were **off unless set**: the component only ran if every one of them
    #: holds a true value (a plugin whose switch defaulted to off and was never turned on).
    must_be_on: tuple[str, ...] = ()
    #: ``(old config key, extension storage key)`` of a login session to move.
    session: tuple[str, str] | None = None
    #: Shipped in the image (installed by the first-start defaults). Others are fetched
    #: from a repository, and only for a component that was configured and on.
    default_package: bool = True
    #: For a component with no setting of its own (a game world, which connects *to* the synth):
    #: it counts as used when a chat history exists under this interface path (the Vessel
    #: writes one per world it visited).
    history_prefix: str = ""
    #: Old key -> the value the old component shipped with, for a component judged by its history:
    #: a key the operator changed (a stored value other than its default) counts as use too, so a
    #: world she was pointed at but never entered still brings its adapter.
    defaults: Mapping[str, str] = field(default_factory=dict)


COMPONENTS: tuple[Component, ...] = (
    Component(
        "official/telegram_bot",
        {"BOTFATHER_TOKEN": "BOTFATHER_TOKEN"},
        required=("BOTFATHER_TOKEN",),
        enabled_keys=("INTERFACE_ENABLED__telegram_bot",),
    ),
    Component(
        "official/telegram",
        {
            "TELEGRAM_API_ID": "TELEGRAM_API_ID",
            "TELEGRAM_API_HASH": "TELEGRAM_API_HASH",
            "TELEGRAM_PHONE": "TELEGRAM_PHONE",
            "TELEGRAM_USE_SYNTH_AVATAR": "TELEGRAM_USE_SYNTH_AVATAR",
            "TELEGRAM_BACKLOG_MAX_AGE_SECONDS": "TELEGRAM_BACKLOG_MAX_AGE_SECONDS",
            "TELEGRAM_RECOVERY_WINDOW_SECONDS": "TELEGRAM_RECOVERY_WINDOW_SECONDS",
            "TELEGRAM_CALLS_ENABLED": "TELEGRAM_CALLS_ENABLED",
            "TELEGRAM_CALL_ALLOWED_IDS": "TELEGRAM_CALL_ALLOWED_IDS",
            "TELEGRAM_CALL_RX_RATE": "TELEGRAM_CALL_RX_RATE",
            "TELEGRAM_CALL_RX_CHANNELS": "TELEGRAM_CALL_RX_CHANNELS",
            "TELEGRAM_CALL_VIDEO_ENABLED": "TELEGRAM_CALL_VIDEO_ENABLED",
        },
        required=("TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_SESSION"),
        enabled_keys=("INTERFACE_ENABLED__telegram",),
        session=("TELEGRAM_SESSION", "session"),
        default_package=False,
    ),
    Component(
        "official/fluxer",
        {
            "FLUXER_TOKEN": "FLUXER_TOKEN",
            "FLUXER_API_BASE_URL": "FLUXER_API_BASE_URL",
            "FLUXER_GATEWAY_URL": "FLUXER_GATEWAY_URL",
            "FLUXER_API_VERSION": "FLUXER_API_VERSION",
        },
        required=("FLUXER_TOKEN",),
        enabled_keys=("INTERFACE_ENABLED__fluxer_bot",),
    ),
    # The built-in Discord interface was removed in commit 5ef38749 (find its files with
    # ``git log --diff-filter=D -- interface/discord_interface``); official/discord replaces it.
    Component(
        "official/discord",
        {
            "DISCORD_BOT_TOKEN": "DISCORD_BOT_TOKEN",
            "DISCORD_BOT_USE_SYNTH_AVATAR": "DISCORD_BOT_USE_SYNTH_AVATAR",
            "LIVE_TRAINER_ONLY_VOICE": "DISCORD_VOICE_TRAINER_ONLY",
        },
        required=("DISCORD_BOT_TOKEN",),
        enabled_keys=("INTERFACE_ENABLED__discord_bot",),
        default_package=False,
    ),
    # Gemini Live was an in-tree engine behind the Live selector. ``GEMINI_API_KEY`` alone says
    # nothing (the LLM engines use it too): it counts as used when the operator **chose** a Live
    # engine (``LIVE_CORTEX``), and then the engine of the same name is fetched with its options.
    Component(
        "official/gemini_live",
        {
            "GEMINI_API_KEY": "GEMINI_API_KEY",
            "LIVE_AFFECTIVE_DIALOG": "GEMINI_LIVE_AFFECTIVE_DIALOG",
            "LIVE_PROACTIVE_AUDIO": "GEMINI_LIVE_PROACTIVE_AUDIO",
            "LIVE_THINKING_LEVEL": "GEMINI_LIVE_THINKING_LEVEL",
            "LIVE_THINKING_BUDGET": "GEMINI_LIVE_THINKING_BUDGET",
        },
        required=("GEMINI_API_KEY", "LIVE_CORTEX"),
        unset_values={"LIVE_CORTEX": ("default", "none")},
        default_package=False,
    ),
    Component(
        "official/matrix",
        {
            "MATRIX_HOMESERVER": "MATRIX_HOMESERVER",
            "MATRIX_USER": "MATRIX_USER",
            "MATRIX_PASSWORD": "MATRIX_PASSWORD",
            "MATRIX_ACCESS_TOKEN": "MATRIX_ACCESS_TOKEN",
            "MATRIX_DEVICE_ID": "MATRIX_DEVICE_ID",
            "MATRIX_DEVICE_NAME": "MATRIX_DEVICE_NAME",
            "MATRIX_ALLOWED_ROOMS": "MATRIX_ALLOWED_ROOMS",
            "MATRIX_AUTO_JOIN": "MATRIX_AUTO_JOIN",
            "MATRIX_INVITE_POLICY": "MATRIX_INVITE_POLICY",
            "MATRIX_PRIVATE_MESSAGES": "MATRIX_PRIVATE_MESSAGES",
            "MATRIX_TRUSTED_USERS": "MATRIX_TRUSTED_USERS",
        },
        required=("MATRIX_USER",),
        enabled_keys=("INTERFACE_ENABLED__matrix_chat",),
        default_package=False,
    ),
    Component(
        "official/radio_host",
        {
            "AZURACAST_BASE_URL": "AZURACAST_BASE_URL",
            "AZURACAST_API_KEY": "AZURACAST_API_KEY",
            "AZURACAST_STATION_ID": "AZURACAST_STATION_ID",
            "AZURACAST_STREAMER_USERNAME": "AZURACAST_STREAMER_USERNAME",
            "AZURACAST_STREAMER_PASSWORD": "AZURACAST_STREAMER_PASSWORD",
            "RADIO_HOST_LANGUAGE": "RADIO_HOST_LANGUAGE",
            "RADIO_HOST_ANNOUNCE_IF_NO_LISTENERS": "RADIO_HOST_ANNOUNCE_IF_NO_LISTENERS",
            "RADIO_HOST_POLL_INTERVAL_S": "RADIO_HOST_POLL_INTERVAL_S",
            "RADIO_HOST_INTERMISSION": "RADIO_HOST_INTERMISSION",
            "RADIO_HOST_LISTENER_HISTORY": "RADIO_HOST_LISTENER_HISTORY",
            "RADIO_HOST_VOX_ENGINE": "RADIO_HOST_VOX_ENGINE",
            "RADIO_HOST_GAIN_DB": "RADIO_HOST_GAIN_DB",
            "RADIO_HOST_NEXT_SONG_ANNOUNCEMENT": "RADIO_HOST_NEXT_SONG_ANNOUNCEMENT",
            "RADIO_HOST_ON_THE_FLY_TIMEOUT_S": "RADIO_HOST_ON_THE_FLY_TIMEOUT_S",
        },
        required=("AZURACAST_BASE_URL", "AZURACAST_API_KEY", "AZURACAST_STATION_ID"),
        # The radio host's own switch defaulted to off: it ran only if it was turned on.
        must_be_on=("RADIO_HOST_ENABLED",),
        default_package=False,
    ),
    # The local voice and hearing engines were built in. They need nothing filled in to work,
    # and both packages are in the image, so only the settings an operator changed move.
    Component(
        "official/vox_kitten",
        {
            "KITTEN_MODEL": "KITTEN_MODEL",
            "KITTEN_SPEED": "KITTEN_SPEED",
            "KITTEN_LANGUAGE_MODELS": "KITTEN_LANGUAGE_MODELS",
        },
    ),
    Component(
        "official/auris_vosk",
        {"VOSK_LANGUAGE": "VOSK_LANGUAGE", "VOSK_MODEL": "VOSK_MODEL"},
    ),
    # The document skill had no setting. An existing synth past its first start never gets the
    # new defaults, so it is fetched here, unless the plugin had been switched off.
    Component(
        "official/document_skill",
        {},
        enabled_keys=("PLUGIN_ENABLED__document_skill",),
        default_package=False,
    ),
    # The 3D avatar of the chat page was built into the Core. It is the VRM renderer extension
    # now, so a synth that updates past its first start gets it fetched (the first start has it
    # among the defaults); with no setting of its own it is used by every synth with an avatar.
    Component("official/vrm_renderer", {}, default_package=False),
    # The weather plugin worked on its defaults. Its report went to an interface id or a path;
    # the extension takes either in its chat setting. The plugin's switch is named after its
    # module. An existing synth past its first start gets the extension fetched here.
    Component(
        "official/weather",
        {
            "WEATHER_FETCH_TIME": "WEATHER_FETCH_TIME",
            "WEATHER_DAILY_REPORT_ENABLED": "WEATHER_DAILY_REPORT_ENABLED",
            "WEATHER_DAILY_REPORT_TIME": "WEATHER_DAILY_REPORT_TIME",
            "WEATHER_DAILY_REPORT_LANGUAGE": "WEATHER_DAILY_REPORT_LANGUAGE",
            "WEATHER_DAILY_REPORT_INTERFACE": "WEATHER_DAILY_REPORT_TO",
        },
        enabled_keys=("PLUGIN_ENABLED__weather_plugin", "PLUGIN_ENABLED__weather"),
        default_package=False,
    ),
    Component(
        "official/openai_api",
        {
            "OLLAMA_HOST": "OPENAI_API_HOST",
            "OLLAMA_MAX_HISTORY": "OPENAI_API_MAX_HISTORY",
            "OLLAMA_COMPLETION_TIMEOUT": "OPENAI_API_TIMEOUT",
        },
        # No mandatory setting: the server ran on its defaults unless it was switched off.
        enabled_keys=("OLLAMA_SERVER_ENABLED", "INTERFACE_ENABLED__ollama_serve"),
    ),
    # RetroXR connects to the synth and has no setting of its own: if she ever visited a room,
    # the Vessel wrote a chat history under ``vessel/retroxr``, and the adapter is fetched.
    Component(
        "official/retroxr",
        {},
        default_package=False,
        history_prefix="vessel/retroxr",
    ),
    # Minecraft was a Rift Vessel sub-plugin. It has settings (a server address) and a history
    # (``vessel/minecraft``): either one says she used it. Skin upload (``MINECRAFT_SKIN_FILE``)
    # and its public base URL are gone; the skin is a web address now.
    Component(
        "official/minecraft",
        {
            "MINECRAFT_SERVER_HOST": "MINECRAFT_SERVER_HOST",
            "MINECRAFT_SERVER_PORT": "MINECRAFT_SERVER_PORT",
            "MINECRAFT_SERVER_VERSION": "MINECRAFT_SERVER_VERSION",
            "MINECRAFT_BRIDGE_HOST": "MINECRAFT_BRIDGE_HOST",
            "MINECRAFT_BRIDGE_PORT": "MINECRAFT_BRIDGE_PORT",
            "MINECRAFT_BRIDGE_RUN_AT_START": "MINECRAFT_BRIDGE_RUN_AT_START",
            "MINECRAFT_BOT_USERNAME_OVERRIDE": "MINECRAFT_BOT_USERNAME_OVERRIDE",
            "MINECRAFT_KNOWN_PLAYERS": "MINECRAFT_KNOWN_PLAYERS",
            "MINECRAFT_SKIN_URL": "MINECRAFT_SKIN_URL",
            "MINECRAFT_SKIN_MODEL": "MINECRAFT_SKIN_MODEL",
            "MINECRAFT_SKIN_COMMAND_TEMPLATES": "MINECRAFT_SKIN_COMMAND_TEMPLATES",
        },
        enabled_keys=("PLUGIN_ENABLED__minecraft",),
        default_package=False,
        history_prefix="vessel/minecraft",
        defaults={
            "MINECRAFT_SERVER_HOST": "127.0.0.1",
            "MINECRAFT_SERVER_PORT": "44383",
            "MINECRAFT_SERVER_VERSION": "",
            "MINECRAFT_SKIN_URL": "",
        },
    ),
)


def old_keys() -> list[str]:
    """Every old config key the migration looks at."""
    keys: set[str] = set()
    for component in COMPONENTS:
        keys.update(component.settings)
        keys.update(component.required)
        keys.update(component.enabled_keys)
        keys.update(component.must_be_on)
        if component.session:
            keys.add(component.session[0])
    return sorted(keys)


@dataclass
class Decision:
    extension_id: str
    #: Carry anything over at all (the old component was really used).
    migrate: bool = False
    #: Install it from a repository if it is not installed (non-default packages).
    install: bool = False
    #: The operator had switched it off: install it if needed, but leave it off.
    switch_off: bool = False
    settings: dict[str, str] = field(default_factory=dict)  # new key -> value
    session: tuple[str, str] | None = None  # (storage key, value)
    reason: str = ""


def _has(value: str | None) -> bool:
    return value is not None and value.strip() != ""


def decide(
    component: Component, rows: Mapping[str, str], used_history: bool = False
) -> Decision:
    """What to do for one old component, given the old config rows (and, for a component
    judged by its history, whether it has one)."""
    decision = Decision(component.extension_id)
    off = any(
        (rows.get(key) or "").strip().lower() in FALSE_WORDS
        for key in component.enabled_keys
    ) or any(
        (rows.get(key) or "").strip().lower() not in TRUE_WORDS
        for key in component.must_be_on
    )
    configured = all(
        _has(rows.get(key))
        and (rows.get(key) or "").strip().lower()
        not in component.unset_values.get(key, ())
        for key in component.required
    )
    changed = any(
        _has(rows.get(key)) and (rows.get(key) or "").strip() != str(default)
        for key, default in component.defaults.items()
    )
    if component.history_prefix and not used_history and not changed:
        decision.reason = (
            "it was never visited (no chat history of it) nor set up: not fetched"
        )
        return decision
    if not configured:
        decision.reason = "its mandatory settings were never filled in: it never worked"
        return decision
    decision.migrate = True
    decision.switch_off = off
    decision.install = not component.default_package and not off
    if off and not component.default_package:
        decision.migrate = False
        decision.reason = "it was switched off: not fetched"
        return decision
    decision.settings = {
        new: rows[old] for old, new in component.settings.items() if _has(rows.get(old))
    }
    if component.session and _has(rows.get(component.session[0])):
        decision.session = (component.session[1], rows[component.session[0]])
    decision.reason = "switched off" if off else "in use"
    return decision


class LegacyPort(Protocol):
    def installed(self, extension_id: str) -> bool: ...

    def install(self, extension_id: str) -> str | None:
        """Install a non-default package from a trusted repository and grant what it
        declares. Returns an error text, or ``None``."""
        ...

    def set_enabled(self, extension_id: str, enabled: bool) -> None: ...

    async def has_history(self, prefix: str) -> bool:
        """Whether a chat history exists under the interface path ``prefix``."""
        ...

    async def copy_setting(self, extension_id: str, key: str, value: str) -> bool:
        """Set the extension's ``key`` unless it already holds a non-default value.
        Returns whether it was written."""
        ...

    async def copy_session(self, extension_id: str, key: str, value: str) -> bool:
        """Store the login session unless one is already there."""
        ...


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)

    def add(self, line: str) -> None:
        self.lines.append(line)


async def migrate(
    rows: Mapping[str, str],
    port: LegacyPort,
    components: Iterable[Component] = COMPONENTS,
) -> Report:
    """Apply :func:`decide` for every component. Never raises for one component."""
    report = Report()
    for component in components:
        used_history = False
        if component.history_prefix:
            try:
                used_history = await port.has_history(component.history_prefix)
            except Exception as exc:  # noqa: BLE001 - no answer is "no sign of use"
                report.add(f"{component.extension_id}: history not readable ({exc})")
        decision = decide(component, rows, used_history)
        ext = decision.extension_id
        if not decision.migrate:
            report.add(f"{ext}: nothing to carry over ({decision.reason})")
            continue
        try:
            if decision.install and not port.installed(ext):
                error = port.install(ext)
                if error:
                    report.add(
                        f"{ext}: was in use but could not be installed ({error}); "
                        "install it from Plugins > Store and its settings will be picked up"
                    )
                    continue
                report.add(f"{ext}: installed (it was in use)")
            if not port.installed(ext):
                report.add(f"{ext}: not installed, nothing carried over")
                continue
            written = [
                key
                for key, value in decision.settings.items()
                if await port.copy_setting(ext, key, value)
            ]
            if decision.session and await port.copy_session(ext, *decision.session):
                written.append("session")
            if decision.switch_off:
                port.set_enabled(ext, False)
            report.add(
                f"{ext}: {decision.reason}; carried over "
                f"{', '.join(written) if written else 'nothing new'}"
            )
        except Exception as exc:  # noqa: BLE001 - one component must not stop the others
            report.add(f"{ext}: migration failed ({type(exc).__name__}: {exc})")
    return report
