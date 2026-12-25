from typing import Any, Dict

import pytest

from agent import LanAgentState, apply_command


def test_apply_command_invalid_body() -> None:
    state = LanAgentState(token="t")
    status, body = apply_command(state, None, "switch", {"switch": "on"})
    assert status == 400
    assert body == {"error": "invalid_body"}


def test_apply_command_device_not_found() -> None:
    state = LanAgentState(token="t")
    status, body = apply_command(state, "dev1", "switch", {"switch": "on"})
    assert status == 404
    assert body == {"error": "device_not_found"}


def test_apply_command_success(monkeypatch: pytest.MonkeyPatch) -> None:
    state = LanAgentState(token="t")
    state.keys["dev1"] = {"devicekey": "k"}
    state.snapshots["dev1"] = {"deviceid": "dev1", "host": "192.168.1.8"}

    def fake_send(
        _state: LanAgentState,
        host: str,
        command: str,
        data: Dict[str, Any],
        deviceid: str,
    ) -> Dict[str, Any]:
        assert host == "192.168.1.8"
        assert command == "switch"
        assert data == {"switch": "off"}
        assert deviceid == "dev1"
        return {"status": 200, "body": {"error": 0}}

    monkeypatch.setattr("agent.send_zeroconf", fake_send)
    status, body = apply_command(state, "dev1", "switch", {"switch": "off"})
    assert status == 200
    assert body == {"ok": True, "result": {"status": 200, "body": {"error": 0}}}


def test_apply_command_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    state = LanAgentState(token="t")
    state.snapshots["dev1"] = {"deviceid": "dev1", "host": "192.168.1.8"}

    def boom(*_a: Any, **_k: Any) -> Dict[str, Any]:
        raise ValueError("Missing key for device dev1")

    monkeypatch.setattr("agent.send_zeroconf", boom)
    status, body = apply_command(state, "dev1", "switch", {"switch": "on"})
    assert status == 400
    assert "Missing key" in body["error"]


@pytest.mark.parametrize(
    "result",
    [{"status": 200, "body": {"error": 400}}, {"status": 500, "body": None}, {"status": 500}],
)
def test_apply_command_device_rejected(
    monkeypatch: pytest.MonkeyPatch, result: Dict[str, Any]
) -> None:
    state = LanAgentState(token="t")
    state.snapshots["dev1"] = {"deviceid": "dev1", "host": "192.168.1.8"}
    monkeypatch.setattr("agent.send_zeroconf", lambda *_a, **_k: result)
    status, body = apply_command(state, "dev1", "switch", {"switch": "on"})
    assert status == 502
    assert body == {"error": "device_rejected", "result": result}
