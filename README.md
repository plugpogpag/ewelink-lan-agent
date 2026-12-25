# eWeLink LAN agent

Local HTTP bridge for **eWeLink / SONOFF LAN** (mDNS `_ewelink._tcp` + encrypted `:8081/zeroconf/{cmd}`).

Any client that can reach the HTTP port can talk to this agent — [eWeLink Monitor](https://github.com/plugpogpag/Vite-React-Ewelink-Monitor), Home Assistant scripts, Node/Python tools, `curl`. The agent does **not** log in to eWeLink cloud.

Bind: **`127.0.0.1:18721` by default**. Port is fixed. Set `EWELINK_LAN_BIND=0.0.0.0` (or a LAN IP) to accept clients on another host, e.g. a Raspberry Pi. Auth: **Bearer token on every HTTP route** (including health). WebSocket: **`?token=`** (browsers cannot set `Authorization` on WS).

Thai: Agent บนเครื่องเดียวกับแอป หรือ Raspberry Pi ในวง Wi‑Fi เดียวกับอุปกรณ์ — ดูมิเตอร์ / สั่งสวิตช์โดยไม่ผ่าน cloud

## Not in scope

Not a full [SonoffLAN](https://github.com/AlexxIT/SonoffLAN) clone: no RF, TH climate, DIY-only pairing, or multi-home. No billing / hourly kWh (those stay on CoolKit cloud).

## Requirements

- Python 3.10+
- Same LAN as the devices (mDNS must work)
- A local **`EWELINK_LAN_TOKEN`** (you generate it — not from eWeLink cloud)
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

No `export` needed. The agent reads `.env` on startup. See [Getting `EWELINK_LAN_TOKEN`](#getting-ewelink_lan_token).

Token (first match wins):

1. Process env `EWELINK_LAN_TOKEN`
2. File `.env` next to `agent.py` (`EWELINK_LAN_TOKEN=...`) — does **not** override an existing env var
3. File `.token` next to `agent.py` (raw token string)

A leftover `export EWELINK_LAN_TOKEN=...` in the shell wins over `.env`. `unset EWELINK_LAN_TOKEN` before start, or the agent keeps the old value. Restart after changing `.env` / `.token`.

`.env` and `.token` are gitignored. Do not commit them.

If you vendored this folder inside another repo, `cd` into that folder and run the same commands.

### Raspberry Pi (remote Chrome)

Agent and devices must be on the **same LAN**. Prefer ethernet. On Pi OS Lite 64-bit (Python 3.10+):

```bash
# in .env, same token as eWeLink Monitor → Options → LAN
EWELINK_LAN_TOKEN=...
EWELINK_LAN_BIND=0.0.0.0
```

Then firewall `:18721` to the PC that runs Chrome only, for example:

```bash
sudo ufw allow from 192.168.1.20 to any port 18721 proto tcp
```

In the extension, set **โฮสต์ของ agent** to the Pi’s LAN IP (or `raspberrypi.local`) and allow the Chrome permission prompt. Do **not** forward this port to the internet.

24/7 example unit: [`contrib/ewelink-lan-agent.service`](contrib/ewelink-lan-agent.service) (edit `WorkingDirectory` / user, then `systemctl enable --now`).

## Integration (any system)

1. Start the agent (same host as the app, or a Pi on the LAN with `EWELINK_LAN_BIND`).
2. `PUT /v1/keys` with `deviceid` + `devicekey` (+ optional `uiid` for POWCT poke).
3. Subscribe `ws://127.0.0.1:18721/v1/ws?token=...` (or the Pi IP) for snapshot push **and switch commands** (or poll `GET /v1/devices` + `POST /v1/command`). Decrypt happens inside the agent.
4. Prefer sending `{ id, deviceid, command, data }` on the same WS. `POST /v1/command` remains for `curl` / scripts.

Your app never talks to `:8081` or AES directly.

```
your app  --Bearer-->  :18721 (localhost or Pi)  --zeroconf-->  device:8081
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

**Outbound (agent → client):** same JSON as `GET /v1/devices`. Sent once on connect, then again whenever mDNS updates a snapshot.

**Inbound (client → agent):** same body as `POST /v1/command`, plus optional `id` for correlation:

```json
{ "id": "1", "deviceid": "1000abcdef", "command": "switch", "data": { "switch": "on" } }
```

Reply (not a snapshot — no `devices` key):

```json
{ "id": "1", "ok": true, "result": { "status": 200, "body": { "error": 0 } } }
```

Error: `{ "id": "1", "ok": false, "error": "device_not_found" }` (same codes as HTTP: invalid_body / missing key / zeroconf_error / device_rejected).

```
ws://127.0.0.1:18721/v1/ws?token=<token>
```

Browsers cannot set `Authorization` on WebSocket, so use `?token=`. Non-browser clients may send `Authorization: Bearer <token>` instead.

Wrong / missing token → HTTP `401` (handshake never upgrades).  
Not a websocket `Upgrade` → `400` `{ "error": "expected_websocket" }`

HTTP `GET /v1/devices` + `POST /v1/command` remain for `curl` / scripts.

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
No key → `400` · device HTTP fail → `502` · device refuses the command → `502` `{ "error": "device_rejected", "result": { ... } }`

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

## Getting `EWELINK_LAN_TOKEN`

This is **not** from eWeLink / CoolKit. You generate it on this machine. It only authenticates **your app ↔ this agent** (`127.0.0.1:18721`).

Thai: Token นี้สุ่มเองบนเครื่อง ไม่ได้ขอจาก cloud — ใช้ล็อกไม่ให้คนอื่นยิง agent บน localhost

```bash
python3 -c "import secrets; print('EWELINK_LAN_TOKEN=' + secrets.token_urlsafe(24))" > .env
```

Or copy `.env.example` → `.env` and put any long random string:

```
EWELINK_LAN_TOKEN=replace-with-a-long-random-string
```

Restart the agent after changing it. Then use the **same value** everywhere:

HTTP:

```
Authorization: Bearer <token>
```

WebSocket / [eWeLink Monitor](https://github.com/plugpogpag/Vite-React-Ewelink-Monitor) (Options → LAN):

```
ws://127.0.0.1:18721/v1/ws?token=<same token>
```

Do not confuse with `devicekey`:

| Value | Source | Purpose |
|-------|--------|---------|
| `EWELINK_LAN_TOKEN` | You generate it (`.env` / `.token`) | Lock the local HTTP / WS API |
| `devicekey` | CoolKit thing list | Decrypt and command the real device |

## Getting `devicekey`

CoolKit `GET /v2/device/thing` → each `thingList[].itemData.devicekey` (not `apikey`).  
If the API omits it, paste the key into your client and `PUT /v1/keys`.

Treat `devicekey` like a password. Do not log or commit it.

## Security

- Default listen is **localhost only**. `EWELINK_LAN_BIND=0.0.0.0` exposes `:18721` on the LAN — restrict with a firewall to your Chrome PC; **never** expose it to the internet.
- Share one Bearer token between agent and **your** client only (the value in `.env` / `.token`).
- mDNS may fail in containers / sandboxes; HTTP still starts but devices stay empty until discovery works.

## Tests

```bash
.venv/bin/python -m pytest -v
```

Crypto + mDNS TXT parse (`ewelink_lan.py`), WebSocket framing (`ws_frames.py`), bind env (`load_bind`), and `apply_command`. Run `agent.py` on a real home LAN to verify discovery.

## Used by

- [eWeLink Monitor](https://github.com/plugpogpag/Vite-React-Ewelink-Monitor) Chrome extension (Options → LAN)

## License

MIT (same as eWeLink Monitor unless you add a `LICENSE` file here).
