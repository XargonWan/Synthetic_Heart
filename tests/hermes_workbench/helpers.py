"""Shared helpers for isolated Hermes Workbench tests (no live env or DB)."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

from plugins.hermes_workbench import wb_wire

TEST_TOKEN = "d18_synth_0123456789abcdefghijklmnopqrstuvwxyz"
CARD_ID_1 = "a" * 32
CARD_ID_2 = "b" * 32
CARD_ID_3 = "c" * 32
CARD_ID_4 = "d" * 64

DEFAULT_SETTINGS: dict[str, Any] = {
    "HERMES_WORKBENCH_ENABLED": False,
    "HERMES_WORKBENCH_ADVISORY_ENABLED": False,
    "HERMES_WORKBENCH_REVIEW_ENABLED": False,
    "HERMES_WORKBENCH_BROKER_TOKEN": "",
    "HERMES_WORKBENCH_BROKER_PORT": 41837,
    "HERMES_WORKBENCH_BROKER_TIMEOUT": 0.4,
    "HERMES_WORKBENCH_OPT_IN_PATHS": "",
    "HERMES_WORKBENCH_CARDS_LIMIT": 3,
    "HERMES_WORKBENCH_ACTIVE_MINUTES": 90,
    "HERMES_WORKBENCH_DISPLAY_WINDOW_HOURS": 24,
    "HERMES_WORKBENCH_REFRESH_SECONDS": 30,
    "HERMES_WORKBENCH_REVIEW_INTERVAL_SECONDS": 300,
    "HERMES_WORKBENCH_REVIEW_QUIET_SECONDS": 1800,
    "HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS": 1800,
    "HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS": 30,
}


class FakeBroker:
    """Tiny loopback broker implementing the exact snapshot/feedback contract."""

    def __init__(self, token: str = TEST_TOKEN) -> None:
        self.token = token
        self.snapshot_items: list[dict[str, Any]] = []
        self.snapshot_requests: list[dict[str, Any]] = []
        self.feedback_requests: list[dict[str, Any]] = []
        self.snapshot_auth: list[str] = []
        self.feedback_auth: list[str] = []
        self.fail_snapshot = False
        self.fail_feedback = False
        self.bad_snapshot_shape = False

        broker = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
                return

            def _send(self, status: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                auth = self.headers.get("Authorization", "")
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    data = json.loads(self.rfile.read(length) or b"{}")
                except Exception:
                    self._send(400, {"ok": False})
                    return
                if auth != f"Bearer {broker.token}":
                    self._send(401, {"ok": False})
                    return
                path = self.path
                if path == "/v1/snapshot":
                    try:
                        wb_wire.validate("snapshot", data)
                    except ValueError:
                        self._send(400, {"ok": False})
                        return
                    broker.snapshot_auth.append(auth)
                    broker.snapshot_requests.append(data)
                    if broker.fail_snapshot:
                        self._send(503, {"ok": False})
                        return
                    if broker.bad_snapshot_shape:
                        self._send(200, {"ok": True, "items": "not-a-list"})
                        return
                    self._send(
                        200,
                        {"ok": True, "items": copy.deepcopy(broker.snapshot_items)},
                    )
                    return
                if path == "/v1/feedback":
                    try:
                        validated = wb_wire.validate("feedback", data)
                    except ValueError:
                        self._send(400, {"ok": False})
                        return
                    broker.feedback_auth.append(auth)
                    broker.feedback_requests.append(validated)
                    if broker.fail_feedback:
                        self._send(503, {"ok": False})
                        return
                    note_id = hashlib.sha256(
                        f"note-{len(broker.feedback_requests)}".encode("utf-8")
                    ).hexdigest()
                    self._send(
                        200, {"ok": True, "note_id": note_id, "status": "queued"}
                    )
                    return
                self._send(404, {"ok": False})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def close(self) -> None:
        try:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)
        except Exception:
            pass


def make_card(
    *,
    work_id: str = CARD_ID_1,
    revision: int = 1,
    profile: str = "workshop",
    project: str = "farmfarm-next",
    goal: str = "Make glowing plants light the ground",
    change: str = "Moonbell preview looks bright in the scene",
    question: str = "Ground not checked with bloom off",
    state: str = "active",
    updated_at: float | None = None,
    expires_at: float | None = None,
    feedback_status: str = "none",
    now: float | None = None,
) -> dict[str, Any]:
    import time

    current = time.time() if now is None else float(now)
    return {
        "project": project,
        "goal": goal,
        "change": change,
        "question": question,
        "state": state,
        "work_id": work_id,
        "revision": revision,
        "profile": profile,
        "updated_at": current - 600 if updated_at is None else float(updated_at),
        "expires_at": current + 3600 if expires_at is None else float(expires_at),
        "feedback_status": feedback_status,
    }


def make_message(
    *,
    interface_path: str = "telegram_bot/555",
    user_id: int = 555,
    chat_type: str = "private",
    text: str = "hello",
    grillo_beat: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        chat_id=interface_path.rsplit("/", 1)[-1],
        interface_path=interface_path,
        message_id=1,
        text=text,
        from_user=SimpleNamespace(
            id=user_id,
            username="Dee",
            first_name="Dee",
            last_name="",
            full_name="Dee",
        ),
        chat=SimpleNamespace(id=user_id, type=chat_type, title="Dee"),
        date=datetime.now(timezone.utc),
        reply_to_message=None,
        grillo_beat=grillo_beat,
    )


def assemble_prompt(
    *,
    message: Any,
    interface_name: str | None,
    interface_path: str | None,
    context_section: dict[str, Any],
    text: str = "hello",
    is_grillo_internal: bool = False,
):
    """Call the real prompt assembler and return (prompt_dict, PromptRequest)."""
    from core.prompt_engine import _assemble_prompt_request

    prompt_dict: dict[str, Any] = {
        "instructions": "JSON rules",
        "actions": {},
        "input": {
            "type": "message",
            "interface": interface_name,
            "payload": {
                "text": text,
                "current_chat": {
                    "interface_path": interface_path,
                    "interface": interface_name,
                },
            },
        },
    }
    req = _assemble_prompt_request(
        prompt_dict=prompt_dict,
        context_section=context_section,
        text=text,
        interface_name=interface_name,
        interface_path=interface_path,
        message=message,
        is_grillo_internal=is_grillo_internal,
        beat_type="",
        is_voice_input=False,
        resolved_language=None,
        resolved_message_tone=None,
        image_data=None,
        attachments=None,
        allowed_action_types=None,
    )
    return prompt_dict, req


def render_messages(req: Any) -> list[dict[str, Any]]:
    from core.prompt_renderers import OpenAIRenderer

    return OpenAIRenderer(req).render()
