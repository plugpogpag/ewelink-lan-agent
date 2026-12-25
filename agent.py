from __future__ import annotations

import hmac
import http.client
import json
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Dict, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zeroconf import ServiceBrowser, Zeroconf

from ewelink_lan import decrypt_payload, encrypt_payload, parse_mdns_properties
from ws_frames import ws_accept_key, ws_encode_frame, ws_read_frame


LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 18721
AUTH_ENV_VAR = "EWELINK_LAN_TOKEN"
BIND_ENV_VAR = "EWELINK_LAN_BIND"
MDNS_SERVICE_TYPE = "_ewelink._tcp.local."
POWCT_UIIDS: Set[int] = {15, 32, 181, 182, 190, 262, 277}


class WsClient:
    def __init__(self, wfile: BinaryIO) -> None:
        self.wfile = wfile
        self.lock = threading.Lock()
        self.alive = True

    def send_raw(self, frame: bytes) -> bool:
        with self.lock:
            if not self.alive:
                return False
            try:
                self.wfile.write(frame)
                self.wfile.flush()
                return True
            except Exception:
                self.alive = False
                return False


@dataclass
class LanAgentState:
    token: str
    keys: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    snapshots: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    seq: int = 0
    powct_started: Set[str] = field(default_factory=set)
    zeroconf: Optional[Zeroconf] = None
    ws_clients: Set[WsClient] = field(default_factory=set)
    # Bumped on mDNS remove; cleared on add. In-flight probes ignore stale gens.
    mdns_gone_gen: Dict[str, int] = field(default_factory=dict)

    def next_sequence(self) -> str:
        with self.lock:
            self.seq += 1
            return str(self.seq)


def _token_ok(supplied: str, expected: str) -> bool:
    """Constant-time token check (avoids timing leaks)."""
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def _now_ms() -> int:
    return int(time.time() * 1000)


def snapshot_devices_payload(state: LanAgentState) -> bytes:
    with state.lock:
        devices = list(state.snapshots.values())
    return json.dumps({"devices": devices}, separators=(",", ":")).encode("utf-8")


def broadcast_devices(state: LanAgentState) -> None:
    frame = ws_encode_frame(0x1, snapshot_devices_payload(state))
    with state.lock:
        clients = list(state.ws_clients)
    dead: list[WsClient] = []
    for client in clients:
        if not client.send_raw(frame):
            dead.append(client)
    if not dead:
        return
    with state.lock:
        for client in dead:
            state.ws_clients.discard(client)


def _parse_host(host: str) -> Tuple[str, int]:
    if ":" in host:
        name, port_str = host.rsplit(":", 1)
        try:
            return name, int(port_str)
        except ValueError:
            return name, 8081
    return host, 8081


def send_zeroconf(
    state: LanAgentState,
    host: str,
    command: str,
    data: Dict[str, Any],
    deviceid: str,
) -> Dict[str, Any]:
    with state.lock:
        key_info = state.keys.get(deviceid)
    if not key_info:
        raise ValueError(f"Missing key for device {deviceid}")

    devicekey = key_info["devicekey"]
    sequence = state.next_sequence()
    base_body = {
        "sequence": sequence,
        "deviceid": deviceid,
        "selfApikey": "123",
        "data": data,
    }
    enc = encrypt_payload(data, devicekey)
    base_body.update(enc)

    body_bytes = json.dumps(base_body, separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json"}

    host_name, port = _parse_host(host)
    path = f"/zeroconf/{command}"

    def _post_once() -> Tuple[int, bytes]:
        conn = http.client.HTTPConnection(host_name, port, timeout=5)
        try:
            conn.request("POST", path, body_bytes, headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    try:
        status, resp_body = _post_once()
    except ConnectionResetError:
        status, resp_body = _post_once()

    if not resp_body:
        return {"status": status}

    try:
        payload = json.loads(resp_body.decode("utf-8"))
    except Exception:
        payload = None

    # Best-effort decrypt if the device responded with encrypted payload
    if isinstance(payload, dict):
        data_b64 = payload.get("data")
        iv_b64 = payload.get("iv")
        encrypt_flag = payload.get("encrypt")
        if encrypt_flag and isinstance(data_b64, str) and isinstance(iv_b64, str):
            try:
                decrypted = decrypt_payload(data_b64, iv_b64, devicekey)
                payload["data"] = decrypted
            except Exception:
                pass

    return {"status": status, "body": payload}


def apply_command(
    state: LanAgentState,
    deviceid: Any,
    command: Any,
    data: Any,
) -> Tuple[int, Dict[str, Any]]:
    """Run a LAN zeroconf command. Shared by HTTP POST /v1/command and WS /v1/ws."""
    if not isinstance(deviceid, str) or not isinstance(command, str):
        return 400, {"error": "invalid_body"}
    if not isinstance(data, dict):
        data = {}

    with state.lock:
        snap = state.snapshots.get(deviceid)

    if not snap or not snap.get("host"):
        return 404, {"error": "device_not_found"}

    try:
        result = send_zeroconf(state, snap["host"], command, data, deviceid)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except Exception as exc:
        return 502, {"error": "zeroconf_error", "detail": str(exc)}

    # Devices refuse with an HTTP error, or with HTTP 200 and a non-zero body error.
    body = result.get("body")
    if result["status"] >= 400 or (isinstance(body, dict) and body.get("error")):
        return 502, {"error": "device_rejected", "result": result}

    return 200, {"ok": True, "result": result}


def _zeroconf_probe_alive(result: Dict[str, Any]) -> bool:
    """True when the device returned a Sonoff zeroconf success body."""
    body = result.get("body")
    return isinstance(body, dict) and body.get("error") == 0


def _apply_mdns_gone_result(
    state: LanAgentState,
    deviceid: str,
    generation: int,
    alive: bool,
    params: Optional[Dict[str, Any]] = None,
) -> None:
    with state.lock:
        if state.mdns_gone_gen.get(deviceid) != generation:
            return
        snap = state.snapshots.get(deviceid)
        if not snap:
            return
        snap["online"] = alive
        snap["updatedAt"] = _now_ms()
        if alive and isinstance(params, dict):
            snap["params"] = params
    broadcast_devices(state)


def _probe_after_mdns_gone(
    state: LanAgentState,
    deviceid: str,
    host: str,
    generation: int,
) -> None:
    # Sleepy wall switches often drop mDNS while :8081 still answers.
    alive = False
    params: Optional[Dict[str, Any]] = None
    try:
        result = send_zeroconf(state, host, "getState", {}, deviceid)
        alive = _zeroconf_probe_alive(result)
        body = result.get("body")
        if alive and isinstance(body, dict) and isinstance(body.get("data"), dict):
            params = body["data"]
    except Exception:
        alive = False
    _apply_mdns_gone_result(state, deviceid, generation, alive, params)


class EwelinkMdnsListener:
    def __init__(self, state: LanAgentState) -> None:
        self.state = state

    def remove_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        deviceid = self._deviceid_from_name(name)
        if not deviceid:
            return
        with self.state.lock:
            snap = self.state.snapshots.get(deviceid)
            if not snap:
                return
            host = snap.get("host")
            has_key = deviceid in self.state.keys
            generation = self.state.mdns_gone_gen.get(deviceid, 0) + 1
            self.state.mdns_gone_gen[deviceid] = generation

        if isinstance(host, str) and host and has_key:
            # Keep current online until probe finishes (avoid false offline flicker).
            thread = threading.Thread(
                target=_probe_after_mdns_gone,
                args=(self.state, deviceid, host, generation),
                daemon=True,
            )
            thread.start()
            return

        _apply_mdns_gone_result(self.state, deviceid, generation, False)

    def add_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        self._update_from_service(zeroconf, service_type, name)

    def update_service(self, zeroconf: Zeroconf, service_type: str, name: str) -> None:
        self._update_from_service(zeroconf, service_type, name)

    def _deviceid_from_name(self, name: str) -> Optional[str]:
        short = name.split(".", 1)[0]
        lowered = short.lower()
        if lowered.startswith("ewelink") and len(short) >= 18:
            return short[8:18]
        return None

    def _update_from_service(
        self, zeroconf: Zeroconf, service_type: str, name: str
    ) -> None:
        info = zeroconf.get_service_info(service_type, name)
        if not info:
            return

        deviceid = self._deviceid_from_name(name)
        if not deviceid:
            return

        host = None
        if info.addresses:
            host = socket.inet_ntoa(info.addresses[0])

        props: Dict[str, str] = {}
        for key, value in info.properties.items():
            k = key.decode("utf-8") if isinstance(key, bytes) else str(key)
            if isinstance(value, bytes):
                props[k] = value.decode("utf-8", errors="ignore")
            else:
                props[k] = str(value)

        parsed = parse_mdns_properties(props)

        with self.state.lock:
            # Cancel in-flight offline probes for this device.
            self.state.mdns_gone_gen.pop(deviceid, None)
            snap = self.state.snapshots.get(deviceid, {}).copy()
            snap["deviceid"] = deviceid
            snap["host"] = host or snap.get("host")
            snap["localtype"] = parsed.get("localtype")
            snap["seq"] = parsed.get("seq")
            snap["updatedAt"] = _now_ms()
            snap["online"] = True

            if (
                parsed.get("encrypt")
                and parsed.get("raw")
                and parsed.get("iv")
                and deviceid in self.state.keys
            ):
                key_info = self.state.keys[deviceid]
                try:
                    params = decrypt_payload(
                        parsed["raw"], parsed["iv"], key_info["devicekey"]
                    )
                    snap["params"] = params
                except Exception:
                    # Decrypt failed; POWCT devices will be poked separately.
                    pass

            self.state.snapshots[deviceid] = snap

            key_info = self.state.keys.get(deviceid)
            start_poker = (
                key_info is not None
                and isinstance(key_info.get("uiid"), int)
                and key_info.get("uiid") in POWCT_UIIDS
            )

        if start_poker:
            self._ensure_powct_poker(deviceid)
        broadcast_devices(self.state)

    def _ensure_powct_poker(self, deviceid: str) -> None:
        with self.state.lock:
            if deviceid in self.state.powct_started:
                return
            self.state.powct_started.add(deviceid)

        thread = threading.Thread(
            target=_powct_poke_loop, args=(self.state, deviceid), daemon=True
        )
        thread.start()


def _powct_poke_loop(state: LanAgentState, deviceid: str) -> None:
    # If params still missing after mDNS, sledonline after ~5s; getState ~59s apart.
    while True:
        with state.lock:
            key_info = state.keys.get(deviceid)
            snap = state.snapshots.get(deviceid)

        if key_info is None or snap is None or not snap.get("host"):
            return

        if "params" not in snap:
            time.sleep(5)
            try:
                send_zeroconf(
                    state,
                    snap["host"],
                    "sledonline",
                    {"switch": "on"},
                    deviceid,
                )
            except Exception:
                pass

        time.sleep(59)

        with state.lock:
            key_info = state.keys.get(deviceid)
            snap = state.snapshots.get(deviceid)

        if key_info is None or snap is None or not snap.get("host"):
            return

        try:
            send_zeroconf(state, snap["host"], "getState", {}, deviceid)
        except Exception:
            # Continue loop; transient LAN errors are expected.
            pass


class LanRequestHandler(BaseHTTPRequestHandler):
    server: "LanHttpServer"

    def log_message(self, format: str, *args: Any) -> None:  # type: ignore[override]
        # Keep stdout clean; rely on caller for logging if needed.
        return

    def _require_auth(self) -> bool:
        token = self.server.state.token
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._send_unauthorized()
            return False
        supplied = auth.split(" ", 1)[1]
        if not _token_ok(supplied, token):
            self._send_unauthorized()
            return False
        return True

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_unauthorized(self) -> None:
        body = json.dumps({"error": "unauthorized"}).encode("utf-8")
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Bearer realm="ewelink-lan"')
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_not_found(self) -> None:
        self._send_json(404, {"error": "not_found"})

    def _read_json_body(self) -> Dict[str, Any]:
        length_str = self.headers.get("Content-Length")
        if not length_str:
            return {}
        try:
            length = int(length_str)
        except ValueError:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def _ws_token(self, parsed_query: str) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth.split(" ", 1)[1]
        tokens = parse_qs(parsed_query).get("token") or []
        return tokens[0] if tokens else ""

    def _handle_websocket(self, parsed_query: str) -> None:
        if self.headers.get("Upgrade", "").lower() != "websocket":
            self._send_json(400, {"error": "expected_websocket"})
            return
        if not _token_ok(self._ws_token(parsed_query), self.server.state.token):
            self._send_unauthorized()
            return
        key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if not key:
            self._send_json(400, {"error": "invalid_ws"})
            return

        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws_accept_key(key))
        self.end_headers()

        client = WsClient(self.wfile)
        with self.server.state.lock:
            self.server.state.ws_clients.add(client)
        try:
            client.send_raw(ws_encode_frame(0x1, snapshot_devices_payload(self.server.state)))
            while True:
                opcode, payload = ws_read_frame(self.rfile)
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    client.send_raw(ws_encode_frame(0xA, payload))
                    continue
                if opcode == 0x1:
                    self._handle_ws_text(client, payload)
        except Exception:
            pass
        finally:
            client.alive = False
            with self.server.state.lock:
                self.server.state.ws_clients.discard(client)

    def _handle_ws_text(self, client: WsClient, payload: bytes) -> None:
        try:
            body = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(body, dict):
            return
        if "deviceid" not in body and "command" not in body:
            return

        status, reply = apply_command(
            self.server.state,
            body.get("deviceid"),
            body.get("command"),
            body.get("data"),
        )
        out = dict(reply)
        req_id = body.get("id")
        if req_id is not None:
            out["id"] = req_id
        out["ok"] = status == 200
        client.send_raw(
            ws_encode_frame(0x1, json.dumps(out, separators=(",", ":")).encode("utf-8"))
        )

    def do_GET(self) -> None:  # type: ignore[override]
        parsed = urlparse(self.path)
        if parsed.path == "/v1/ws":
            self._handle_websocket(parsed.query)
            return

        if not self._require_auth():
            return

        if parsed.path == "/v1/health":
            self._send_json(200, {"ok": True})
            return

        if parsed.path == "/v1/devices":
            with self.server.state.lock:
                devices = list(self.server.state.snapshots.values())
            self._send_json(200, {"devices": devices})
            return

        self._send_not_found()

    def do_PUT(self) -> None:  # type: ignore[override]
        if not self._require_auth():
            return

        if self.path != "/v1/keys":
            self._send_not_found()
            return

        body = self._read_json_body()
        devices = body.get("devices")
        if not isinstance(devices, list):
            self._send_json(400, {"error": "invalid_body"})
            return

        with self.server.state.lock:
            for item in devices:
                if not isinstance(item, dict):
                    continue
                deviceid = item.get("deviceid")
                devicekey = item.get("devicekey")
                if not deviceid or not devicekey:
                    continue
                stored: Dict[str, Any] = {"deviceid": deviceid, "devicekey": devicekey}
                if "uiid" in item:
                    stored["uiid"] = item["uiid"]
                if "sledOnline" in item:
                    stored["sledOnline"] = item["sledOnline"]
                self.server.state.keys[deviceid] = stored
            save_keys(self.server.state.keys)
        self._send_json(200, {"ok": True})

    def do_POST(self) -> None:  # type: ignore[override]
        if not self._require_auth():
            return

        if self.path != "/v1/command":
            self._send_not_found()
            return

        body = self._read_json_body()
        status, reply = apply_command(
            self.server.state,
            body.get("deviceid"),
            body.get("command"),
            body.get("data"),
        )
        self._send_json(status, reply)


class LanHttpServer(ThreadingHTTPServer):
    def __init__(self, state: LanAgentState, bind_host: str = LOCAL_HOST) -> None:
        super().__init__((bind_host, LOCAL_PORT), LanRequestHandler)
        self.state = state
        self.bind_host = bind_host


def load_dotenv() -> None:
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    try:
        with open(env_path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


KEYS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".devicekeys.json")


def save_keys(keys: Dict[str, Dict[str, Any]]) -> None:
    """Persist registered devicekeys (mode 600) so a restart keeps them."""
    tmp = KEYS_PATH + ".tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"devices": list(keys.values())}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, KEYS_PATH)
    except OSError as exc:
        print(f"WARNING: could not save devicekeys: {exc}")


def load_keys() -> Dict[str, Dict[str, Any]]:
    try:
        with open(KEYS_PATH, encoding="utf-8") as f:
            devices = json.load(f).get("devices", [])
    except (OSError, ValueError):
        return {}
    keys: Dict[str, Dict[str, Any]] = {}
    for item in devices:
        if isinstance(item, dict) and item.get("deviceid") and item.get("devicekey"):
            keys[item["deviceid"]] = item
    return keys


def load_bind() -> str:
    raw = (os.environ.get(BIND_ENV_VAR) or "").strip()
    return raw or LOCAL_HOST


def load_token() -> str:
    load_dotenv()
    token = (os.environ.get(AUTH_ENV_VAR) or "").strip()
    if token:
        return token

    token_path = os.path.join(os.path.dirname(__file__), ".token")
    try:
        with open(token_path, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        token = ""

    if token:
        return token

    raise SystemExit(
        f"{AUTH_ENV_VAR}, .env, or .token is required. "
        f"Set {AUTH_ENV_VAR} or create .env / {token_path} before starting the agent."
    )


def start_mdns(state: LanAgentState) -> None:
    try:
        zeroconf = Zeroconf()
    except OSError:
        # ponytail: allow running without mDNS in restricted environments
        # (containers, sandboxes). HTTP API still works; only discovery is
        # disabled.
        state.zeroconf = None
        return

    state.zeroconf = zeroconf
    listener = EwelinkMdnsListener(state)
    ServiceBrowser(zeroconf, MDNS_SERVICE_TYPE, listener)


def main() -> None:
    token = load_token()
    bind_host = load_bind()
    state = LanAgentState(token=token)
    state.keys = load_keys()
    if state.keys:
        print(f"Loaded {len(state.keys)} devicekeys from {KEYS_PATH}")
    start_mdns(state)

    server = LanHttpServer(state, bind_host)
    try:
        print(f"eWeLink LAN agent listening on http://{bind_host}:{LOCAL_PORT}")
        if bind_host not in ("127.0.0.1", "localhost", "::1"):
            print(
                f"WARNING: bound beyond localhost ({BIND_ENV_VAR}={bind_host}). "
                "Restrict :18721 with a firewall; do not expose it to the internet."
            )
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down agent...")
    finally:
        server.shutdown()
        server.server_close()
        if state.zeroconf is not None:
            state.zeroconf.close()


if __name__ == "__main__":
    main()

