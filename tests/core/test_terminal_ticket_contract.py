"""Bind the PTY ticket response to the canonical wire contract and shared fixture."""

import json
from pathlib import Path

import pytest

from inv.contracts import validate_contract
from inv.errors import DomainError

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "contracts" / "fixtures" / "terminal-ticket-result.json"
INPUT_FIXTURE = ROOT / "contracts" / "fixtures" / "terminal-ticket-input.json"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_shared_terminal_ticket_response_fixture_matches_kernel_contract():
    validate_contract("TerminalTicketResult", _fixture())


def test_shared_terminal_ticket_request_fixture_matches_kernel_contract():
    request = json.loads(INPUT_FIXTURE.read_text(encoding="utf-8"))
    validate_contract("TerminalTicketInput", request)
    with pytest.raises(DomainError, match="VAL-0002"):
        validate_contract("TerminalTicketInput", {})


def test_every_terminal_ticket_response_field_is_load_bearing():
    value = _fixture()
    for field in list(value):
        broken = {key: item for key, item in value.items() if key != field}
        with pytest.raises(DomainError, match="VAL-0002"):
            validate_contract("TerminalTicketResult", broken)


@pytest.mark.parametrize(
    "field,value",
    [
        ("ticket", "not-a-ticket"),
        ("expiresAt", "not-a-date"),
        ("sessionId", "not-a-uuid"),
        ("websocketPath", "wss://attacker.invalid/socket"),
    ],
)
def test_terminal_ticket_rejects_invalid_security_boundary_fields(field, value):
    body = _fixture()
    body[field] = value
    with pytest.raises(DomainError, match="VAL-0002"):
        validate_contract("TerminalTicketResult", body)


def test_terminal_ticket_response_rejects_frontend_aliases_and_extra_fields():
    body = _fixture()
    body["ticketId"] = body.pop("ticket")
    body["ptyWsUrl"] = body.pop("websocketPath")
    with pytest.raises(DomainError, match="VAL-0002"):
        validate_contract("TerminalTicketResult", body)


def test_ticket_first_websocket_frame_matches_kernel_auth_contract():
    validate_contract("TerminalTicketAuthFrame", {"ticket": _fixture()["ticket"]})


def test_ticket_auth_frame_rejects_extra_properties_and_malformed_ticket():
    with pytest.raises(DomainError, match="VAL-0002"):
        validate_contract("TerminalTicketAuthFrame", {"ticket": "not-a-ticket"})
    with pytest.raises(DomainError, match="VAL-0002"):
        validate_contract("TerminalTicketAuthFrame", {"ticket": _fixture()["ticket"], "workspaceId": "wsp_ignored"})


@pytest.mark.parametrize("outcome, code", [
    ("revoked", 4403), ("expired", 4403), ("unknown", 1011), ("blocked", 1011),
])
def test_terminal_close_never_leaks_pending_output(monkeypatch, outcome, code):
    import asyncio
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocket, WebSocketDisconnect
    from inv.app import create_app
    from inv.terminal import TerminalService, TerminalEnding

    origin = "https://studio.test"
    ticket = _fixture()
    final_reads = []

    def frame(self, attachment, data):
        if not data["cursor"]:
            return dict(sequence=0, cursor=3, dataBase64="YWJj")
        if outcome == "revoked":
            raise DomainError("AUTH-0030", "Revoked", 403)
        raise TerminalEnding("AUTH-0070", "Ended", 403)

    def finish(self, attachment):
        final_reads.append(True)
        if outcome == "expired":
            raise DomainError("AUTH-0070", "Expired", 403)
        if outcome == "unknown":
            raise ValueError("Unconfirmed")
        return b"abc-final"

    original = WebSocket.send_json
    async def send(self, data, *args, **kwargs):
        if outcome == "blocked" and data["text"]:
            await asyncio.sleep(10)
        await original(self, data, *args, **kwargs)

    monkeypatch.setattr(WebSocket, "send_json", send)
    monkeypatch.setattr(TerminalService, "redeem", lambda *_: object())
    monkeypatch.setattr(TerminalService, "frame", frame)
    monkeypatch.setattr(TerminalService, "final_output", finish)
    monkeypatch.setattr(TerminalService, "release", lambda *_: None)
    app = create_app(tokens=SimpleNamespace(tenant_id="fixture"), workspace=SimpleNamespace(db=None),
                     allowed_origins=(origin,))
    with TestClient(app).websocket_connect(
        ticket["websocketPath"], headers={"Origin": origin}, subprotocols=["inv-terminal-v1"]
    ) as ws:
        ws.send_json({"ticket": ticket["ticket"]})
        assert ws.receive_json()["text"] == ""
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == code
    assert len(final_reads) == (0 if outcome == "revoked" else 1)
