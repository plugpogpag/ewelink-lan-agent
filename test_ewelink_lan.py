import io
import json

from ewelink_lan import decrypt_payload, encrypt_payload, parse_mdns_properties
from ws_frames import ws_accept_key, ws_encode_frame, ws_read_frame


def test_encrypt_decrypt_roundtrip():
    key = "0123456789abcdef0123456789abcdef"
    original = {"switch": "on", "power": 12.5}
    enc = encrypt_payload(original, key)
    assert enc["encrypt"] is True
    assert isinstance(enc["data"], str)
    assert isinstance(enc["iv"], str)
    assert decrypt_payload(enc["data"], enc["iv"], key) == original


def test_parse_mdns_concatenates_data_chunks():
    props = {
        "type": "plug",
        "seq": "3",
        "encrypt": "true",
        "iv": "YWJjZGVmZ2hpamtsbW5vcA==",
        "data1": "AAA",
        "data2": "BBB",
        "id": "1000abcdef",
    }
    parsed = parse_mdns_properties(props)
    assert parsed["localtype"] == "plug"
    assert parsed["seq"] == "3"
    assert parsed["encrypt"] is True
    assert parsed["raw"] == "AAABBB"
    assert parsed["subdevid"] == "1000abcdef"


def test_ws_accept_key_rfc_example():
    assert ws_accept_key("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_ws_text_roundtrip_masked_and_unmasked():
    payload = json.dumps({"devices": [{"deviceid": "a"}]}).encode("utf-8")
    mask = b"\x01\x02\x03\x04"
    masked = ws_encode_frame(0x1, payload, mask=mask)
    opcode, decoded = ws_read_frame(io.BytesIO(masked))
    assert opcode == 0x1
    assert decoded == payload

    unmasked = ws_encode_frame(0x1, payload)
    opcode, decoded = ws_read_frame(io.BytesIO(unmasked))
    assert opcode == 0x1
    assert decoded == payload
