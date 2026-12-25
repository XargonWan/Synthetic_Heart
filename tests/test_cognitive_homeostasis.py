"""Regression tests for the self-reinforcing outreach loop (cognitive homeostasis).

Live 2026-12-16 (server .42, `refactor/plugin-system`): ten consecutive
observer beats, with no human input, sent seven near-identical "it has been a few
days" messages to the same DM, each paired with a diary entry.

Root causes pinned here, split by how strong the guarantee is:

DETERMINISTIC (code, no model involved)
  * a delivered ``send_message`` is stored as the persona's own line, so the
    awaiting-reply gate and ``own_lines`` can see it;
  * the awaiting-reply gate then closes the conversation, per chat;
  * reflective beats carry the open-outcome line, maintenance beats do not;
  * no new store, no keyword/regex reading of message content.

PROBABILISTIC (prompt wording, only the text is pinned; the model's reaction is
measured live, not here)
  * reaching out is an opportunity, silence is a successful outcome;
  * the diary is independent of speaking and is defined by novelty;
  * rewording, or another language, does not make something new.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import core.action_parser as ap
from plugins.grillo.common_instructions import (
    BEAT_OPEN_OUTCOME,
    OBSERVER_PROACTIVE_INSTRUCTIONS,
    OPEN_OUTCOME_BEAT_TYPES,
)
from plugins.grillo.grillo_impl import GrilloPlugin


# --------------------------------------------------------------------------- #
# Deterministic: the persona's own outbound line is stored by the Core
# --------------------------------------------------------------------------- #
class TestOutboundPersistence:
    def _register(self, monkeypatch, name, iface):
        import core.core_initializer as ci

        monkeypatch.setitem(ci.INTERFACE_REGISTRY, name, iface)

    @pytest.fixture
    def saved(self, monkeypatch):
        calls: list[tuple[str, str]] = []

        async def fake_save(interface_path, message_text, metadata=None):
            calls.append((interface_path, message_text))

        import core.chat_context_manager as ccm

        monkeypatch.setattr(ccm, "save_response_message", fake_save)
        return calls

    @pytest.mark.asyncio
    async def test_delivered_message_is_stored_as_own_line(
        self, monkeypatch, saved
    ) -> None:
        class Iface:
            async def send_message(self, payload, original_message=None):
                return True

        self._register(monkeypatch, "tg_bot", Iface())
        result = await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"text": "ciao Jay", "interface_path": "tg_bot/9"},
            },
            context={"grillo_beat": True, "beat_type": "observer"},
            bot=None,
            original_message=None,
        )
        assert result["ok"] is True
        assert saved == [("tg_bot/9", "ciao Jay")]

    @pytest.mark.asyncio
    async def test_failed_delivery_is_not_stored(self, monkeypatch, saved) -> None:
        class Iface:
            async def send_message(self, payload, original_message=None):
                return False

        self._register(monkeypatch, "tg_bot", Iface())
        await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"text": "never arrived", "interface_path": "tg_bot/9"},
            },
            context={},
            bot=None,
            original_message=None,
        )
        assert saved == []

    @pytest.mark.asyncio
    async def test_storage_failure_never_breaks_delivery(self, monkeypatch) -> None:
        async def boom(*_a, **_k):
            raise RuntimeError("db down")

        import core.chat_context_manager as ccm

        monkeypatch.setattr(ccm, "save_response_message", boom)

        class Iface:
            async def send_message(self, payload, original_message=None):
                return True

        self._register(monkeypatch, "tg_bot", Iface())
        result = await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"text": "hi", "interface_path": "tg_bot/9"},
            },
            context={},
            bot=None,
            original_message=None,
        )
        assert result["ok"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text",
        [
            "Ciao, è un po' che non ci sentiamo.",
            "Hey, it has been a while.",
            "やあ、久しぶり。",
            "Привет, давно не виделись.",
        ],
    )
    async def test_storage_is_language_agnostic(self, monkeypatch, saved, text) -> None:
        """The text is stored verbatim; nothing reads or filters it."""

        class Iface:
            async def send_message(self, payload, original_message=None):
                return True

        self._register(monkeypatch, "tg_bot", Iface())
        await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"text": text, "interface_path": "tg_bot/9"},
            },
            context={},
            bot=None,
            original_message=None,
        )
        assert saved == [("tg_bot/9", text)]

    @pytest.mark.asyncio
    async def test_media_only_message_stores_nothing(self, saved) -> None:
        await ap._persist_outbound_message(
            {"interface_path": "tg_bot/9", "media": ["/app/x.png"]}
        )
        assert saved == []

    def _tts_runner(self, monkeypatch, execute):
        class FakeVox:
            @staticmethod
            def get_supported_action_types():
                return ["tts_speak"]

            @staticmethod
            async def execute_action(action, context, bot, original_message):
                return execute(action, context, bot, original_message)

        async def no_diary(*_a, **_k):
            return None

        import core.debrief as debrief

        async def no_debrief(*_a, **_k):
            return None

        monkeypatch.setattr(ap, "_ACTION_PLUGINS", [FakeVox()])
        monkeypatch.setattr(ap, "validate_action", lambda *a, **k: (True, []))
        monkeypatch.setattr(ap, "_create_diary_entry_for_actions", no_diary)
        monkeypatch.setattr(debrief, "run_debrief", no_debrief)

    @pytest.mark.asyncio
    async def test_merged_voice_reply_is_stored_as_own_line(
        self, monkeypatch, saved
    ) -> None:
        """message_chain merges a reply into tts_speak and removes its
        send_message action; the Core must still write the persona's line or
        the next prompt re-answers the already-answered turn."""

        self._tts_runner(monkeypatch, lambda *a: {"status": "success"})
        action = {
            "type": "tts_speak",
            "payload": {
                "text": "[calm] spoken form",
                "__merged_text": "[calm] the reply text",
                "interface_path": "telegram_bot/5208932647",
            },
        }
        result = await ap.run_actions(
            [action],
            context={"interface": "telegram_bot", "from_debrief": True},
            bot=None,
            original_message=SimpleNamespace(
                interface_path="telegram_bot/5208932647"
            ),
        )
        assert result["processed"] == [action]
        assert saved == [("telegram_bot/5208932647", "[calm] the reply text")]

    @pytest.mark.asyncio
    async def test_unmerged_tts_reply_is_not_stored(self, monkeypatch, saved) -> None:
        """An auto-injected tts_speak alongside a surviving send_message has no
        __merged_text; that message action owns the history write."""

        self._tts_runner(monkeypatch, lambda *a: {"status": "success"})
        action = {
            "type": "tts_speak",
            "payload": {
                "text": "spoken only",
                "interface_path": "telegram_bot/5208932647",
            },
        }
        result = await ap.run_actions(
            [action],
            context={"interface": "telegram_bot", "from_debrief": True},
            bot=None,
            original_message=SimpleNamespace(
                interface_path="telegram_bot/5208932647"
            ),
        )
        assert result["processed"] == [action]
        assert saved == []

    @pytest.mark.asyncio
    async def test_failed_tts_text_fallback_is_stored(
        self, monkeypatch, saved
    ) -> None:
        """When Vox synthesis fails and its text fallback delivered the merged
        reply, that delivered text is the persona's line and must be stored."""

        self._tts_runner(
            monkeypatch,
            lambda *a: {"status": "error", "reason": "tts_failed_fallback_sent"},
        )
        action = {
            "type": "tts_speak",
            "payload": {
                "text": "[calm] spoken form",
                "__merged_text": "[calm] the reply text",
                "interface_path": "telegram_bot/5208932647",
            },
        }
        result = await ap.run_actions(
            [action],
            context={"interface": "telegram_bot", "from_debrief": True},
            bot=None,
            original_message=SimpleNamespace(
                interface_path="telegram_bot/5208932647"
            ),
        )
        assert result["failed_actions"][0]["result_reason"] == (
            "tts_failed_fallback_sent"
        )
        assert saved == [("telegram_bot/5208932647", "[calm] the reply text")]


# --------------------------------------------------------------------------- #
# Deterministic: once stored, the existing gate closes the chat (per chat)
# --------------------------------------------------------------------------- #
class TestAwaitingReplyClosesAfterOwnOutreach:
    """Several consecutive beats, no human input: only the first may speak.

    Drives the real `_collect_eligible_targets` with a history in which the
    persona's newest line is the outreach it just sent. Eligibility is decided
    from timestamps and senders only, in any language.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("own_text", ["Ciao!", "Hello!", "こんにちは", "Привет"])
    async def test_chat_is_held_after_own_line(self, monkeypatch, own_text) -> None:
        import importlib

        gco = importlib.import_module(
            "plugins.grillo.grillo_chat_observer.grillo_chat_observer"
        )

        now = datetime.now(timezone.utc)
        human = {
            "sender_name": "Jay",
            "sender_id": "1",
            "message_text": "Ok",
            "timestamp": (now - timedelta(days=3)).isoformat(),
        }
        own = {
            "sender_name": "self",
            "sender_id": "self",
            "message_text": own_text,
            "timestamp": (now - timedelta(minutes=45)).isoformat(),
        }

        async def fake_recent(limit):
            return [{"interface_path": "telegram/1", "last_used": now.timestamp()}]

        histories = {"with_own": [human, own], "without_own": [human]}
        state = {"k": "with_own"}

        async def fake_load(path):
            return list(histories[state["k"]])

        import core.chat_history_cache as chc
        import core.interface_paths as ipaths

        monkeypatch.setattr(ipaths, "get_recent_interface_paths", fake_recent)
        monkeypatch.setattr(chc, "load_chat_history", fake_load)

        plugin = gco.GrilloChatObserverPlugin()
        plugin.block_on_self_last = True
        plugin.quiet_minutes = 5
        plugin.activity_window_days = 30
        plugin.self_last_window_minutes = 720

        held = await plugin._collect_eligible_targets(5)
        assert held, "target list should still describe the chat"
        assert held[0]["awaiting_reply"] is True
        assert held[0]["eligible"] is False

        # Control: without the persona's own line the same chat is open. This is
        # the state the server was in, because the line was never stored.
        state["k"] = "without_own"
        open_ = await plugin._collect_eligible_targets(5)
        assert open_[0]["eligible"] is True

    @pytest.mark.asyncio
    async def test_gate_is_per_chat_not_per_person(self, monkeypatch) -> None:
        import importlib

        gco = importlib.import_module(
            "plugins.grillo.grillo_chat_observer.grillo_chat_observer"
        )

        now = datetime.now(timezone.utc)

        def mk(sender, ago_min):
            return {
                "sender_name": sender,
                "sender_id": sender,
                "message_text": "x",
                "timestamp": (now - timedelta(minutes=ago_min)).isoformat(),
            }

        paths = ["telegram/1", "discord_bot/2"]
        hist = {
            "telegram/1": [mk("Jay", 4000), mk("self", 40)],
            "discord_bot/2": [mk("Anna", 3000)],
        }

        async def fake_recent(limit):
            return [{"interface_path": p, "last_used": now.timestamp()} for p in paths]

        async def fake_load(path):
            return list(hist[path])

        import core.chat_history_cache as chc
        import core.interface_paths as ipaths

        monkeypatch.setattr(ipaths, "get_recent_interface_paths", fake_recent)
        monkeypatch.setattr(chc, "load_chat_history", fake_load)
        plugin = gco.GrilloChatObserverPlugin()
        plugin.block_on_self_last = True
        plugin.quiet_minutes = 5
        plugin.activity_window_days = 30
        plugin.self_last_window_minutes = 720

        out = {
            t["interface_path"]: t for t in await plugin._collect_eligible_targets(5)
        }
        assert out["telegram/1"]["eligible"] is False
        assert out["discord_bot/2"]["eligible"] is True


# --------------------------------------------------------------------------- #
# Deterministic: which beats get the open outcome
# --------------------------------------------------------------------------- #
class TestOpenOutcomeBeats:
    @staticmethod
    async def _enqueue(monkeypatch, beat_type, prompt="BASE PROMPT"):
        got = {}

        async def fake_enqueue(
            bot,
            message,
            context_memory=None,
            interface_id=None,
            original_message=None,
            priority=None,
        ):
            got["text"] = message.text

        import core.message_queue as mq

        monkeypatch.setattr(mq, "enqueue_low_priority", fake_enqueue)
        plugin = GrilloPlugin()

        async def no_log(**_k):
            return 1

        monkeypatch.setattr(plugin, "create_activity_log", no_log)
        await plugin._enqueue_with_low_priority(prompt, beat_type)
        return got["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("beat", sorted(OPEN_OUTCOME_BEAT_TYPES))
    async def test_reflective_beats_may_end_empty(self, monkeypatch, beat) -> None:
        text = await self._enqueue(monkeypatch, beat)
        assert text.startswith("BASE PROMPT")
        assert text.endswith(BEAT_OPEN_OUTCOME)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("beat", ["memory_consolidation", "diary_consolidation"])
    async def test_maintenance_beats_are_untouched(self, monkeypatch, beat) -> None:
        text = await self._enqueue(monkeypatch, beat)
        assert text == "BASE PROMPT"

    def test_every_open_outcome_beat_has_a_diary_only_allowlist(self) -> None:
        plugin = GrilloPlugin()
        for beat in OPEN_OUTCOME_BEAT_TYPES:
            assert plugin._get_allowed_action_types_for_beat(beat) == [
                "create_personal_diary_entry"
            ]

    def test_empty_beat_is_not_an_error_for_internal_chat(self) -> None:
        """`{"actions": []}` on a grillo beat must not trigger a correction.

        message_chain demands a reply only for a user-facing, non-internal chat;
        a beat runs on chat -1 and is internal.
        """
        import inspect

        import core.message_chain as mc

        src = inspect.getsource(mc)
        assert "is_internal_chat = chat_id == -1" in src
        assert "and not is_internal_chat" in src


# --------------------------------------------------------------------------- #
# Prompt wording (probabilistic: only the text is pinned)
# --------------------------------------------------------------------------- #
class TestWording:
    def test_outreach_is_an_opportunity_and_silence_succeeds(self) -> None:
        t = OBSERVER_PROACTIVE_INSTRUCTIONS
        assert "never an obligation" in t
        assert "equally successful outcomes" in t
        assert "the purpose of the beat" not in t

    def test_diary_is_independent_of_speaking_in_both_directions(self) -> None:
        t = OBSERVER_PROACTIVE_INSTRUCTIONS
        assert "a diary entry is NOT required" in t
        assert "whether or not you also speak" in t
        assert "when you do have such a thought, do not skip it" in t
        # The old coupling must be gone.
        assert "pair the outward message" not in t

    def test_rewording_is_not_novelty(self) -> None:
        assert "other words or another language" in OBSERVER_PROACTIVE_INSTRUCTIONS

    def test_open_outcome_defines_worth_by_novelty_not_by_chance(self) -> None:
        t = BEAT_OPEN_OUTCOME
        assert "not a quota" in t
        assert "genuinely yours" in t
        assert "when you have one, write it" in t
        assert '{"actions": []}' in t

    def test_wording_has_no_language_specific_trigger_words(self) -> None:
        """The blocks describe structure and judgement; they carry no word list."""
        for block in (OBSERVER_PROACTIVE_INSTRUCTIONS, BEAT_OPEN_OUTCOME):
            assert "keyword" not in block.lower()
            assert "regex" not in block.lower()


# --------------------------------------------------------------------------- #
# Deterministic: a beat's send_message passes the repeat gate (live 2026-12-20:
# the unified path skipped it and a beat re-sent its own line into a group)
# --------------------------------------------------------------------------- #
class TestBeatRepeatGateOnSendMessage:
    LINE = "Did Alonza or Din ever mention which movie it was after that?"

    @pytest.fixture
    def chat(self, monkeypatch):
        import core.chat_history_cache as chc
        import core.chat_context_manager as ccm
        import core.core_initializer as ci

        async def history(path):
            return [
                {"text": "mi ero perso questo", "sender_name": "Din"},
                {"text": self.LINE, "sender_name": "self", "sender_id": "self"},
            ]

        async def no_save(*_a, **_k):
            return None

        sent: list[str] = []

        class Iface:
            async def send_message(self, payload, original_message=None):
                sent.append(payload["text"])
                return True

        monkeypatch.setattr(chc, "load_chat_history", history)
        monkeypatch.setattr(ccm, "save_response_message", no_save)
        monkeypatch.setitem(ci.INTERFACE_REGISTRY, "tg_bot", Iface())
        return sent

    async def _send(self, text: str, context: dict) -> dict:
        return await ap._dispatch_send_message(
            {
                "type": "send_message",
                "payload": {"text": text, "interface_path": "tg_bot/-100"},
            },
            context=context,
            bot=None,
            original_message=None,
        )

    @pytest.mark.asyncio
    async def test_a_beat_repeating_its_own_line_is_held_and_recorded(
        self, monkeypatch, chat
    ) -> None:
        import core.beat_delivery_guard as guard

        recorded: list[tuple] = []

        async def recorder(activity_log_id, reason):
            recorded.append((activity_log_id, reason))

        monkeypatch.setattr(guard, "_recorders", [recorder])
        ctx = {"grillo_beat": True, "beat_type": "observer", "activity_log_id": 7}
        result = await self._send(self.LINE, ctx)
        assert result["delivered"] is False and "repeat" in result["suppressed"]
        assert chat == []
        assert recorded and recorded[0][0] == 7

    @pytest.mark.asyncio
    async def test_a_new_line_and_an_ordinary_reply_are_delivered(self, chat) -> None:
        ctx = {"grillo_beat": True, "beat_type": "observer"}
        assert (await self._send("Alla fine l'avete visto?", ctx))["ok"] is True
        # Not a beat: a person's turn is never held by the beat gates.
        assert (await self._send(self.LINE, {}))["ok"] is True
        assert chat == ["Alla fine l'avete visto?", self.LINE]
