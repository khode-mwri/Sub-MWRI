#!/usr/bin/env python3
"""Tests for src/formats.py. Run: python tests/test_formats.py"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import formats  # noqa: E402

try:  # optional: YAML is not a declared dependency, so the test must pass without it
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def entry(**over) -> dict:
    base = {
        "name": "mwri 🇩🇪 🧘🏽 1",
        "scheme": "vless",
        "host": "1.2.3.4",
        "port": 443,
        "uuid": "11111111-2222-3333-4444-555555555555",
        "password": "",
        "method": "",
        "network": "ws",
        "tls": True,
        "sni": "h.example.com",
        "host_header": "h.example.com",
        "path": "/ws",
        "flow": "",
        "service_name": "",
        "alter_id": 0,
        "insecure": False,
        "security": "",
        "fingerprint": "",
        "reality_pbk": "",
        "reality_sid": "",
    }
    base.update(over)
    return base


def clash_proxies(text: str) -> list[str]:
    """The `proxies:` block, split per `  - ` item (no YAML needed)."""
    lines = text.splitlines()
    start = lines.index("proxies:")
    blocks: list[list[str]] = []
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        if line.startswith("  - "):
            blocks.append([line[4:]])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def test_plain_and_base64() -> None:
    links = ["vless://a", "trojan://b"]
    plain = formats.to_plain(links)
    assert plain == "vless://a\ntrojan://b\n"
    assert formats.to_plain([]) == ""
    assert formats.to_plain(["", "  "]) == ""

    encoded = formats.to_base64(plain)
    assert "\n" not in encoded
    assert base64.b64decode(encoded).decode("utf-8") == plain
    # emoji + Persian survive the round trip
    fancy = "mwri 🇮🇷 🧘🏽 1 — تست\n"
    assert base64.b64decode(formats.to_base64(fancy)).decode("utf-8") == fancy
    print("  to_plain / to_base64 round-trip OK")


def test_clash_structure() -> None:
    entries = [
        entry(),
        entry(scheme="vmess", alter_id=0, network="tcp", sni="v.example.com", name="mwri 🇺🇸 🧘🏽 2"),
        entry(scheme="trojan", password="secret", uuid="", name="mwri 🇫🇮 🧘🏽 3"),
        entry(
            scheme="ss",
            method="aes-256-gcm",
            password="sspass",
            uuid="",
            network="tcp",
            tls=False,
            name="mwri 🧘🏽 4",
        ),
    ]
    text = formats.to_clash_yaml(entries)

    assert "proxies:" in text
    assert "proxy-groups:" in text
    assert "type: select" in text
    assert "MATCH,MWRI" in text

    blocks = clash_proxies(text)
    assert len(blocks) == 4, f"expected 4 proxies, got {len(blocks)}"

    for block, expected_type in zip(blocks, ["vless", "vmess", "trojan", "ss"]):
        for key in ("name:", "type:", "server:", "port:"):
            assert key in block, f"{expected_type}: missing {key} in\n{block}"
        assert f"type: {expected_type}" in block

    # per-protocol required fields
    assert '"uuid"' not in text  # quoted keys must not leak from json.dumps
    assert "uuid: " in blocks[0] and "uuid: " in blocks[1]
    assert "alterId: 0" in blocks[1]
    assert "password: " in blocks[2]
    assert "cipher: " in blocks[3]

    assert "ws-opts:" in blocks[0] and "path: " in blocks[0]
    assert "servername: " in blocks[0]
    assert "tls: true" in blocks[0]

    if yaml is not None:
        parsed = yaml.safe_load(text)
        assert isinstance(parsed, dict)
        assert len(parsed["proxies"]) == 4
        assert parsed["proxy-groups"][0]["type"] == "select"
        assert parsed["proxy-groups"][0]["proxies"] == [p["name"] for p in parsed["proxies"]]
        assert all(
            set(("name", "type", "server", "port")) <= set(proxy) for proxy in parsed["proxies"]
        )
        assert parsed["proxies"][0]["port"] == 443
        assert parsed["proxies"][0]["uuid"].startswith("1111")
        print("  clash YAML: parsed by PyYAML, 4 proxies, group + rules OK")
    else:  # pragma: no cover
        print("  clash YAML: structural assertions only (PyYAML not installed) OK")


def test_clash_skips_unknown_protocols() -> None:
    entries = [
        entry(scheme="ssr", method="aes-256-cfb", password="p", name="ssr"),
        entry(scheme="hy2", password="p", uuid="", name="hy2"),
        entry(scheme="hysteria", password="p", uuid="", name="hysteria"),
        entry(scheme="tuic", password="p", name="tuic"),
        entry(),  # vless, the only supported one
    ]
    text = formats.to_clash_yaml(entries)
    blocks = clash_proxies(text)
    assert len(blocks) == 1, blocks
    assert "type: vless" in blocks[0]
    for scheme in ("ssr", "hy2", "hysteria", "tuic"):
        assert f'type: "{scheme}"' not in text
        assert f"type: {scheme}" not in text
    print("  clash: ssr/hy2/hysteria/tuic skipped, never emitted broken OK")


def test_clash_reality_and_transports() -> None:
    entries = [
        entry(
            security="reality",
            reality_pbk="abcdefgh",
            reality_sid="0a1b",
            fingerprint="chrome",
            network="tcp",
            flow="xtls-rprx-vision",
        ),
        entry(scheme="trojan", password="p", uuid="", network="grpc", service_name="svc",
              name="trojan grpc"),
        entry(network="h2", name="h2 node"),
    ]
    text = formats.to_clash_yaml(entries)
    blocks = clash_proxies(text)
    assert "reality-opts:" in blocks[0]
    assert "public-key:" in blocks[0] and "short-id:" in blocks[0]
    assert "client-fingerprint:" in blocks[0]
    assert "flow: " in blocks[0]
    assert "grpc-opts:" in blocks[1] and "grpc-service-name:" in blocks[1]
    assert "h2-opts:" in blocks[2]
    print("  clash: reality-opts / flow / grpc / h2 emitted OK")


def test_clash_duplicate_names_and_empty() -> None:
    text = formats.to_clash_yaml([entry(), entry()])
    assert len(clash_proxies(text)) == 1, "duplicate names must collapse"

    text = formats.to_clash_yaml([])
    assert "proxies: []" in text
    assert "proxy-groups:" in text
    if yaml is not None:
        parsed = yaml.safe_load(text)
        assert parsed["proxies"] == []
        assert parsed["proxy-groups"] == []
    print("  clash: duplicate names collapse, empty input stays valid YAML OK")


def test_clash_escaping() -> None:
    nasty = 'na"me: with\nnewline and \\ backslash 🇩🇪'
    text = formats.to_clash_yaml([entry(name=nasty)])
    assert "name: " in text

    blocks = clash_proxies(text)
    assert len(blocks) == 1
    # the emitted scalar is a JSON string: quotes and newlines are escaped
    assert '\\"' in blocks[0]
    assert "\\n" in blocks[0]

    if yaml is not None:
        parsed = yaml.safe_load(text)
        assert parsed["proxies"][0]["name"] == nasty, parsed["proxies"][0]["name"]
        print("  clash: quoting/escaping round-trips through PyYAML OK")
    else:  # pragma: no cover
        print("  clash: quoting/escaping structurally OK (PyYAML not installed)")


def test_singbox_json() -> None:
    entries = [
        entry(),
        entry(scheme="vmess", name="vmess node", network="tcp"),
        entry(scheme="trojan", password="secret", uuid="", name="trojan node"),
        entry(
            scheme="ss",
            method="aes-128-gcm",
            password="p",
            uuid="",
            tls=False,
            name="ss node",
        ),
        entry(scheme="ssr", method="aes-256-cfb", password="p", name="ssr node"),
        entry(scheme="tuic", password="p", name="tuic node"),
    ]
    text = formats.to_singbox_json(entries)
    parsed = json.loads(text)  # must be valid JSON

    assert list(parsed) == ["outbounds"]
    outbounds = parsed["outbounds"]
    assert outbounds[-1]["type"] == "selector", "the selector must come last"
    selector = outbounds[-1]
    assert selector["tag"] == formats.CLASH_GROUP_NAME
    assert selector["default"] == selector["outbounds"][0]

    protocol = outbounds[:-1]
    assert [o["type"] for o in protocol] == ["vless", "vmess", "trojan", "shadowsocks"]
    assert len(selector["outbounds"]) == len(protocol)
    assert selector["outbounds"] == [o["tag"] for o in protocol]

    for outbound in protocol:
        assert isinstance(outbound["server_port"], int)
        assert outbound["server"] and outbound["tag"]

    assert protocol[0]["uuid"].startswith("1111")
    assert protocol[0]["tls"]["enabled"] is True
    assert protocol[0]["transport"]["type"] == "ws"
    assert protocol[1]["alter_id"] == 0
    assert protocol[2]["password"] == "secret"
    assert protocol[2]["tls"]["enabled"] is True
    assert protocol[3]["method"] == "aes-128-gcm"
    assert "ssr" not in text and "tuic" not in text
    print("  singbox: valid JSON, 4 protocol outbounds + trailing selector OK")


def test_singbox_empty_and_escaping() -> None:
    parsed = json.loads(formats.to_singbox_json([]))
    assert parsed == {"outbounds": []}

    nasty = 'node "quoted" \\ 🇮🇷'
    parsed = json.loads(formats.to_singbox_json([entry(name=nasty)]))
    assert parsed["outbounds"][0]["tag"] == nasty
    print("  singbox: empty input and escaping OK")


def main() -> int:
    tests = [
        test_plain_and_base64,
        test_clash_structure,
        test_clash_skips_unknown_protocols,
        test_clash_reality_and_transports,
        test_clash_duplicate_names_and_empty,
        test_clash_escaping,
        test_singbox_json,
        test_singbox_empty_and_escaping,
    ]
    print(f"test_formats: {len(tests)} test functions (PyYAML: {'yes' if yaml else 'no'})")
    for test in tests:
        test()
    print(f"OK — test_formats ({len(tests)}/{len(tests)} passed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
