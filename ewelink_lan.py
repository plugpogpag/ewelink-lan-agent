from __future__ import annotations

import base64
import hashlib
import json
import os

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def encrypt_payload(data: dict, devicekey: str) -> dict:
    plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
    key = hashlib.md5(devicekey.encode("utf-8")).digest()
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    return {
        "encrypt": True,
        "data": base64.b64encode(ciphertext).decode("utf-8"),
        "iv": base64.b64encode(iv).decode("utf-8"),
    }


def decrypt_payload(data_b64: str, iv_b64: str, devicekey: str) -> dict:
    key = hashlib.md5(devicekey.encode("utf-8")).digest()
    ciphertext = base64.b64decode(data_b64)
    iv = base64.b64decode(iv_b64)
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = dec.update(ciphertext) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plain = unpadder.update(padded) + unpadder.finalize()
    plain = plain.rstrip(b"\x02")
    return json.loads(plain)


def parse_mdns_properties(props: dict[str, str]) -> dict:
    raw = "".join(props[f"data{i}"] for i in range(1, 5) if f"data{i}" in props)
    encrypt = str(props.get("encrypt", "")).lower() in ("1", "true")
    return {
        "localtype": props.get("type"),
        "seq": props.get("seq"),
        "encrypt": encrypt,
        "iv": props.get("iv"),
        "raw": raw,
        "subdevid": props.get("id"),
    }
