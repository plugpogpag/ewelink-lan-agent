# eWeLink LAN agent (v1.1.0)

รันบนเครื่องเดียวกับ Chrome และอยู่ Wi‑Fi เดียวกับ POWCT/สวิตช์

```bash
cd companion
python3 -m venv .venv  # ถ้ายังไม่มี
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c "import secrets; open('.token','w').write(secrets.token_urlsafe(24))"
export EWELINK_LAN_TOKEN=$(cat .token)
.venv/bin/python agent.py
```

พอร์ต `18721` เท่านั้น (`127.0.0.1`). วาง token เดียวกับ Options → แท็บ LAN.
