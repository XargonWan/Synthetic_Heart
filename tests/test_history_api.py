from fastapi.testclient import TestClient
from core.webui import SynthWebUIInterface


def create_client():
    ui = SynthWebUIInterface(autostart=False)
    return TestClient(ui.app)


def test_history_chat_returns_messages_and_interface_paths(monkeypatch):
    # Mock get_conn_ctx to avoid connecting to the live database during test execution
    from tests.test_grillo_beat_system import _create_mock_db_context

    mock_ctx, _ = _create_mock_db_context()
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: mock_ctx)

    client = create_client()
    # Simpler: directly test the endpoint when no messages exist returns success and empty lists
    r = client.get("/api/history/chat")
    assert r.status_code == 200
    d = r.json()
    assert "messages" in d and isinstance(d["messages"], list)
    assert "interface_paths" in d and isinstance(d["interface_paths"], list)


def test_history_chat_carries_the_pretty_name_of_each_chat(monkeypatch):
    from datetime import datetime, timezone

    from tests.test_grillo_beat_system import _create_mock_db_context

    mock_ctx, cursor = _create_mock_db_context()
    when = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    cursor.fetchall.return_value = [
        ("telegram_bot/-100123", "Jay", "hi", when, None),
        ("matrix/unknown", "Sam", "yo", when, None),
    ]
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: mock_ctx)

    async def fake_paths():
        return [
            {
                "interface_path": "telegram_bot/-100123",
                "display": "Telegram / MOG",
            }
        ]

    monkeypatch.setattr("core.interface_paths.list_interface_paths", fake_paths)

    d = create_client().get("/api/history/chat").json()
    shown = {m["interface_path"]: m["interface_display"] for m in d["messages"]}
    # A known chat shows its pretty name, an unknown one falls back to the raw path.
    assert shown == {
        "telegram_bot/-100123": "Telegram / MOG",
        "matrix/unknown": "matrix/unknown",
    }
    assert d["interface_labels"] == {"telegram_bot/-100123": "Telegram / MOG"}
