#!/usr/bin/env python3
"""Fetch devicekeys from eWeLink (CoolKit v2) cloud and push them to the local LAN agent.

Prompts for App ID / App Secret / account / password in the terminal.
Nothing is written to disk. Keys are never printed.
"""
import base64, getpass, hashlib, hmac, json, os, sys, urllib.request, urllib.error

AGENT = "http://127.0.0.1:18721"
HERE = os.path.dirname(os.path.abspath(__file__))


def agent_token():
    with open(os.path.join(HERE, ".env"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("EWELINK_LAN_TOKEN="):
                return line.split("=", 1)[1].strip()
    sys.exit("EWELINK_LAN_TOKEN not found in .env")


def http(method, url, headers, body=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"error": e.code, "msg": e.read().decode(errors="ignore")[:200]}


def sign(secret, msg):
    return base64.b64encode(hmac.new(secret.encode(), msg, hashlib.sha256).digest()).decode()


def oauth_login(appid, secret, ask):
    import secrets as _s, time, urllib.parse
    redirect = ask("Redirect URL ที่ลงทะเบียนไว้ใน dev.ewelink.cc: ")
    seq = str(int(time.time() * 1000))
    q = urllib.parse.urlencode({
        "clientId": appid, "seq": seq,
        "authorization": sign(secret, f"{appid}_{seq}".encode()),
        "redirectUrl": redirect, "grantType": "authorization_code",
        "state": _s.token_hex(4), "nonce": _s.token_hex(4)[:8],
    })
    print("\nเปิดลิงก์นี้ในเบราว์เซอร์ แล้วล็อกอินบัญชี eWeLink:\n")
    print("https://c2ccdn.coolkit.cc/oauth/index.html?" + q + "\n")
    print("ล็อกอินเสร็จ เบราว์เซอร์จะไปที่ Redirect URL (หน้าเปิดไม่ขึ้นก็ไม่เป็นไร)")
    back = ask("คัดลอก URL ทั้งหมดจากแถบที่อยู่มาวางที่นี่: ")
    p = urllib.parse.parse_qs(urllib.parse.urlparse(back).query)
    code = (p.get("code") or [""])[0]
    region = (p.get("region") or ["as"])[0]
    if not code:
        sys.exit("ไม่เจอ code ใน URL")
    body = json.dumps({"code": code, "redirectUrl": redirect,
                       "grantType": "authorization_code"}).encode()
    res = http("POST", f"https://{region}-apia.coolkit.cc/v2/user/oauth/token",
               {"X-CK-Appid": appid, "Authorization": "Sign " + sign(secret, body),
                "Content-Type": "application/json"}, body)
    if res.get("error") != 0:
        sys.exit(f"Token failed: error={res.get('error')} msg={res.get('msg')}")
    return res["data"]["accessToken"], region


def main():
    appid = (sys.argv[1] if len(sys.argv) > 1 else input("CoolKit App ID: ")).strip()
    print(f"Using App ID: {appid} ({len(appid)} chars)")
    sys.stdin.reconfigure(errors="replace")

    def ask(prompt, secret_input=False):
        while True:
            v = (getpass.getpass(prompt) if secret_input else input(prompt)).strip()
            if v and v.isascii():
                return v
            print("  ว่างหรือมีตัวอักษรที่ไม่ใช่ภาษาอังกฤษ (เช็กว่าคีย์บอร์ดเป็นภาษาอังกฤษ) ลองใหม่")

    secret = ask("CoolKit App Secret: ", True)
    if len(secret) % 2 == 0 and secret[: len(secret) // 2] == secret[len(secret) // 2 :]:
        secret = secret[: len(secret) // 2]
        print("  App Secret ถูกวางซ้ำสองรอบ ตัดให้เหลือรอบเดียว")
    print(f"  ได้ App Secret {len(secret)} ตัวอักษร ({secret[:3]}...{secret[-3:]})")
    at, region = oauth_login(appid, secret, ask)

    things = http("GET", f"https://{region}-apia.coolkit.cc/v2/device/thing?num=0",
                  {"X-CK-Appid": appid, "Authorization": "Bearer " + at})
    if things.get("error") != 0:
        sys.exit(f"Thing list failed: error={things.get('error')} msg={things.get('msg')}")

    devices = []
    for t in things["data"].get("thingList", []):
        d = t.get("itemData") or {}
        if d.get("deviceid") and d.get("devicekey"):
            item = {"deviceid": d["deviceid"], "devicekey": d["devicekey"]}
            uiid = (d.get("extra") or {}).get("uiid")
            if uiid is not None:
                item["uiid"] = uiid
            devices.append(item)
            print(f"  {d['deviceid']}  uiid={uiid}  {d.get('name', '')}")
    if not devices:
        sys.exit("No devices with devicekey found")

    r = http("PUT", AGENT + "/v1/keys",
             {"Authorization": "Bearer " + agent_token(), "Content-Type": "application/json"},
             json.dumps({"devices": devices}).encode())
    print(f"Pushed {len(devices)} keys to agent: {r}")


if __name__ == "__main__":
    main()
