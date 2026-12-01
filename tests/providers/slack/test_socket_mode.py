"""Exercise Socket Mode over the gateway's real ASGI WebSocket route."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from emulators.core.hub import EmulatorHub


def test_socket_ack_and_reconnect(make_hub: Callable[..., EmulatorHub]) -> None:
    hub = make_hub("slack")
    with TestClient(hub.gateway, base_url="http://testserver") as client:
        token = client.post("/slack/_emulator/tokens", json={"type": "app"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        assert client.post("/slack/_emulator/actions/configure_events", json={"mode": "socket"}).json()["ok"]

        def ticket() -> str:
            result = client.post("/slack/api/apps.connections.open", headers=headers).json()
            assert result["ok"], result
            parsed = urlsplit(result["url"])
            return parsed.path + "?" + parsed.query

        first_ticket = ticket()
        hub.context("slack").store.collection("_socket_pending").put(
            {"id": "other-app", "envelope_id": "other-app", "payload": {"api_app_id": "OTHER"}}
        )
        with client.websocket_connect(first_ticket) as ws:
            assert ws.receive_json()["type"] == "hello"
            response = client.post("/slack/_emulator/actions/create_channel", json={"name": "socket-test"})
            assert response.json()["ok"]
            envelope = ws.receive_json()
            assert envelope["type"] == "events_api"
            assert envelope["payload"]["event"]["type"] == "channel_created"
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(first_ticket):
            pass
        with client.websocket_connect(ticket()) as ws:
            assert ws.receive_json()["type"] == "hello"
            redelivery = ws.receive_json()
            assert redelivery["envelope_id"] == envelope["envelope_id"]
            ws.send_json({"envelope_id": []})
            ws.send_json({"envelope_id": "unexpected"})
            ws.send_json({"envelope_id": envelope["envelope_id"]})
            deadline = time.monotonic() + 2
            while hub.context("slack").store.collection("_socket_pending").get(envelope["envelope_id"]):
                assert time.monotonic() < deadline
                time.sleep(0.01)
        assert [r["id"] for r in hub.context("slack").store.collection("_socket_pending")] == ["other-app"]


def test_connection_requires_app_scope(make_hub: Callable[..., EmulatorHub]) -> None:
    hub = make_hub("slack")
    with TestClient(hub.gateway) as client:
        bot = client.post("/slack/_emulator/tokens", json={"type": "bot"}).json()["access_token"]
        missing = client.post("/slack/_emulator/tokens", json={"type": "app", "scopes": ["other"]})
        for token, error in [
            (bot, "not_allowed_token_type"),
            (missing.json()["access_token"], "missing_scope"),
        ]:
            result: dict[str, Any] = client.post(
                "/slack/api/apps.connections.open", headers={"Authorization": f"Bearer {token}"}
            ).json()
            assert result["error"] == error


def test_live_socket_prefix_and_host(make_hub: Callable[..., EmulatorHub]) -> None:
    import socket

    import httpx

    websocket = pytest.importorskip("websockets.sync.client")

    from emulators.testing.server import EmulatorServer

    hub = make_hub("slack")
    with EmulatorServer(hub) as server, httpx.Client() as client:
        token = client.post(server.url_for("slack") + "/_emulator/tokens", json={"type": "app"}).json()
        headers = {"Authorization": "Bearer " + token["access_token"]}
        for base, extra in [(server.url_for("slack"), {}), (server.url, {"Host": "slack.com"})]:
            result = client.post(base + "/api/apps.connections.open", headers={**headers, **extra}).json()
            assert result["ok"], result
            parsed = urlsplit(result["url"])
            host = "slack.com" if extra else "127.0.0.1"
            target = f"ws://{host}:{server.port}{parsed.path}?{parsed.query}"
            connection = socket.create_connection(("127.0.0.1", server.port), timeout=5)
            with websocket.connect(target, sock=connection, proxy=None, open_timeout=5) as sock:
                import json

                assert json.loads(sock.recv())["type"] == "hello"
