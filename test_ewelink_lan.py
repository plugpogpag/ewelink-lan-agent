from ewelink_lan import decrypt_payload, encrypt_payload, parse_mdns_properties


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
