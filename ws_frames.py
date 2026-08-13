from __future__ import annotations

import base64
import hashlib
from typing import BinaryIO, Optional, Tuple

WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_INCOMING = 64 * 1024


def ws_accept_key(key: str) -> str:
    digest = hashlib.sha1((key.strip() + WS_MAGIC).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def ws_encode_frame(opcode: int, payload: bytes, mask: Optional[bytes] = None) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    masked_bit = 0x80 if mask is not None else 0x00
    if length < 126:
        header.append(masked_bit | length)
    elif length < 65536:
        header.append(masked_bit | 126)
        header.extend(length.to_bytes(2, "big"))
    else:
        header.append(masked_bit | 127)
        header.extend(length.to_bytes(8, "big"))
    out = payload
    if mask is not None:
        if len(mask) != 4:
            raise ValueError("mask must be 4 bytes")
        header.extend(mask)
        out = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(header) + out


def ws_read_exact(stream: BinaryIO, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf.extend(chunk)
    return bytes(buf)


def ws_read_frame(stream: BinaryIO, max_len: int = WS_MAX_INCOMING) -> Tuple[int, bytes]:
    header = ws_read_exact(stream, 2)
    opcode = header[0] & 0x0F
    if header[0] & 0x70:
        raise ValueError("rsv")
    if not (header[0] & 0x80):
        raise ValueError("fragment")
    masked = bool(header[1] & 0x80)
    length = header[1] & 0x7F
    if length == 126:
        length = int.from_bytes(ws_read_exact(stream, 2), "big")
    elif length == 127:
        length = int.from_bytes(ws_read_exact(stream, 8), "big")
    if length > max_len:
        raise ValueError("too_long")
    mask = ws_read_exact(stream, 4) if masked else None
    payload = ws_read_exact(stream, length) if length else b""
    if mask is not None:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload
