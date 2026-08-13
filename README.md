# eWeLink LAN agent

Local HTTP bridge for **eWeLink / SONOFF LAN** (mDNS `_ewelink._tcp` + encrypted `:8081/zeroconf/{cmd}`).

Any client on the same machine can talk to this agent — [eWeLink Monitor](https://github.com/plugpogpag/Vite-React-Ewelink-Monitor), Home Assistant scripts, Node/Python tools, `curl`. The agent does **not** log in to eWeLink cloud.

Bind: **`127.0.0.1:18721` only**. Port is fixed. Auth: **Bearer token on every HTTP route** (including health). WebSocket: **`?token=`** (browsers cannot set `Authorization` on WS).

Thai: Agent บนเครื่องเดียวกับแอปของคุณ + Wi‑Fi เดียวกับอุปกรณ์ — ดูมิเตอร์ / สั่งสวิตช์โดยไม่ผ่าน cloud

## Not in scope

Not a full [SonoffLAN](https://github.com/AlexxIT/SonoffLAN) clone: no RF, TH climate, DIY-only pairing, or multi-home. No billing / hourly kWh (those stay on CoolKit cloud).

## Requirements

- Python 3.10+
- Same LAN as the devices (mDNS must work)
- Per-device **`devicekey`** (from CoolKit thing list `itemData.devicekey`, or pasted manually)

## Install & run

```bash
git clone https://github.com/plugpogpag/ewelink-lan-agent.git
cd ewelink-lan-agent
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
python3 -c "import secrets; print('EWELINK_LAN_TOKEN=' + secrets.token_urlsafe(24))" > .env
.venv/bin/python agent.py
```

No `export` needed. The agent reads `.env` on startup. Or copy `.env.example` → `.env` and fill in `EWELINK_LAN_TOKEN`.

Token (first match wins):

1. Process env `EWELINK_LAN_TOKEN`
2. File `.env` next to `agent.py` (`EWELINK_LAN_TOKEN=...`) — does **not** override an existing env var
3. File `.token` next to `agent.py` (raw token string)

A leftover `export EWELINK_LAN_TOKEN=...` in the shell wins over `.env`. `unset EWELINK_LAN_TOKEN` before start, or the agent keeps the old value. Restart after changing `.env` / `.token`.

`.env` and `.token` are gitignored. Do not commit them.

If you vendored this folder inside another repo, `cd` into that folder and run the same commands.

## Integration (any system)

1. Start the agent on the **same host** as your app (Chrome extension, HA add-on sidecar, CLI).
2. `PUT /v1/keys` with `deviceid` + `devicekey` (+ optional `uiid` for POWCT poke).
3. Subscribe `ws://127.0.0.1:18721/v1/ws?token=...` for snapshot push (or poll `GET /v1/devices`). Decrypt happens inside the agent.
4. `POST /v1/command` to toggle / query over LAN.

Your app never talks to `:8081` or AES directly.

```
your app  --Bearer-->  127.0.0.1:18721  --zeroconf-->  device:8081
                         (this agent)
```

## HTTP API

Base: `http://127.0.0.1:18721`

All requests:

```
Authorization: Bearer <token>
```

Missing / wrong token → `401` `{ "error": "unauthorized" }`

### `GET /v1/health`

```json
{ "ok": true }
```

### `PUT /v1/keys`

Register keys (merge / upsert). Required before decrypt or command.

```json
{
  "devices": [
    { "deviceid": "1000abcdef", "devicekey": "<32-hex-or-string>", "uiid": 190 }
  ]
}
```

| Field | Required | Notes |
|-------|----------|--------|
| `deviceid` | yes | eWeLink device id |
| `devicekey` | yes | LAN AES key (`MD5(devicekey)` inside agent) |
| `uiid` | no | POWCT-like meters: `15`, `32`, `181`, `182`, `190`, `262`, `277` → agent pokes `sledonline` / `getState` |
| `sledOnline` | no | stored, unused by HTTP |

`200` `{ "ok": true }` · bad body → `400` `{ "error": "invalid_body" }`

### `GET /v1/devices`

```json
{
  "devices": [
    {
      "deviceid": "1000abcdef",
      "host": "192.168.1.50",
      "localtype": "plug",
      "seq": "3",
      "params": { "switch": "on", "power": 12.5, "voltage": 230.1, "current": 0.05 },
      "updatedAt": 1710000000000,
      "online": true
    }
  ]
}
```

- `updatedAt` = Unix **epoch milliseconds**
- `params` only after a successful decrypt (key must be registered)
- `online: false` when mDNS disappears
- Treat snapshot as **stale** if `now - updatedAt` > ~10 s (clients often use 10 000 ms)

### `WS /v1/ws?token=<token>`

Same JSON as `GET /v1/devices`. Sent once on connect, then again whenever mDNS updates a snapshot.

```
ws://127.0.0.1:18721/v1/ws?token=<token>
```

Browsers cannot set `Authorization` on WebSocket, so use `?token=`. Non-browser clients may send `Authorization: Bearer <token>` instead.

Wrong / missing token → HTTP `401` (handshake never upgrades).  
Not a websocket `Upgrade` → `400` `{ "error": "expected_websocket" }`

HTTP `GET /v1/devices` remains for `curl` / scripts.

### `POST /v1/command`

Forwards to `POST http://{host}:8081/zeroconf/{command}` (encrypted).

```json
{
  "deviceid": "1000abcdef",
  "command": "switch",
  "data": { "switch": "on" }
}
```

Multi-outlet:

```json
{
  "deviceid": "1000abcdef",
  "command": "switches",
  "data": {
    "switches": [
      { "outlet": 0, "switch": "on" },
      { "outlet": 1, "switch": "off" }
    ]
  }
}
```

| `command` | Typical `data` |
|-----------|----------------|
| `switch` | `{ "switch": "on" \| "off" }` |
| `switches` | `{ "switches": [{ "outlet": 0, "switch": "on" }, ...] }` |
| `getState` | `{}` |
| `sledonline` | `{ "switch": "on" }` (wake meter TXT) |

`200` `{ "ok": true, "result": { "status": 200, "body": { ... } } }`  
No host yet → `404` `{ "error": "device_not_found" }`  
No key → `400` · device HTTP fail → `502`

## Examples

```bash
# same token the agent loaded (.env preferred; else .token)
TOKEN=$(grep '^EWELINK_LAN_TOKEN=' .env 2>/dev/null | cut -d= -f2-)
TOKEN=${TOKEN:-$(cat .token)}
H="Authorization: Bearer $TOKEN"

curl -s -H "$H" http://127.0.0.1:18721/v1/health

curl -s -X PUT -H "$H" -H 'Content-Type: application/json' \
  -d '{"devices":[{"deviceid":"1000abcdef","devicekey":"YOUR_DEVICEKEY","uiid":190}]}' \
  http://127.0.0.1:18721/v1/keys

curl -s -H "$H" http://127.0.0.1:18721/v1/devices

curl -s -X POST -H "$H" -H 'Content-Type: application/json' \
  -d '{"deviceid":"1000abcdef","command":"switch","data":{"switch":"off"}}' \
  http://127.0.0.1:18721/v1/command
```

Python:

```python
import json, urllib.request

TOKEN = next(
    line.split("=", 1)[1].strip()
    for line in open(".env")
    if line.startswith("EWELINK_LAN_TOKEN=")
)
BASE = "http://127.0.0.1:18721"

def call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req) as res:
        return json.load(res)

call("PUT", "/v1/keys", {"devices": [{"deviceid": "...", "devicekey": "...", "uiid": 190}]})
print(call("GET", "/v1/devices"))
call("POST", "/v1/command", {"deviceid": "...", "command": "switch", "data": {"switch": "on"}})
```

## Getting `devicekey`

CoolKit `GET /v2/device/thing` → each `thingList[].itemData.devicekey` (not `apikey`).  
If the API omits it, paste the key into your client and `PUT /v1/keys`.

Treat `devicekey` like a password. Do not log or commit it.

## Security

- Listens on **localhost only** — do not expose `:18721` to the LAN or internet.
- Share one Bearer token between agent and **your** client only (the value in `.env` / `.token`).
- mDNS may fail in containers / sandboxes; HTTP still starts but devices stay empty until discovery works.

## Tests

```bash
.venv/bin/python -m pytest -v
```

Crypto + mDNS TXT parse (`ewelink_lan.py`) and WebSocket framing (`ws_frames.py`). Run `agent.py` on a real home LAN to verify discovery.

## Used by

- [eWeLink Monitor](https://github.com/plugpogpag/Vite-React-Ewelink-Monitor) Chrome extension (Options → LAN)

## License

MIT (same as eWeLink Monitor unless you add a `LICENSE` file here).
