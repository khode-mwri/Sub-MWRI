#!/usr/bin/env python3
"""Tests for src/extract.py. Run: python tests/test_extract.py"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import extract  # noqa: E402

UUID = "11111111-2222-3333-4444-555555555555"


# --------------------------------------------------------------------------- #
# fixtures (built, not pasted, so they always decode)
# --------------------------------------------------------------------------- #


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def vmess_link(ps: str = "a name", **over) -> str:
    payload = {
        "v": "2",
        "ps": ps,
        "add": "1.2.3.4",
        "port": "443",
        "id": UUID,
        "aid": "0",
        "net": "ws",
        "type": "none",
        "host": "h.example.com",
        "path": "/ws",
        "tls": "tls",
        "sni": "h.example.com",
    }
    payload.update(over)
    return "vmess://" + b64(json.dumps(payload, separators=(",", ":")))


VMESS = vmess_link("source name")
VLESS = (
    f"vless://{UUID}@1.2.3.4:443"
    "?type=ws&security=tls&sni=h.example.com&host=h.example.com&path=%2Fws#source name"
)
VLESS_REALITY = (
    f"vless://{UUID}@5.6.7.8:443"
    "?encryption=none&security=reality&sni=r.example.com&fp=chrome"
    "&pbk=abcdefghijklmnop&sid=0a1b2c3d&flow=xtls-rprx-vision#reality"
)
TROJAN = "trojan://passw0rd@1.2.3.4:443?security=tls&sni=h.example.com&type=ws&path=%2F#t"
HYSTERIA = "hysteria://authpass@1.2.3.4:443?protocol=udp&sni=h.example.com&insecure=1#h"
HY2 = "hysteria2://pw@1.2.3.4:8443?sni=h.example.com&insecure=1#h2"
TUIC = f"tuic://{UUID}:tpw@1.2.3.4:443?alpn=h3&sni=h.example.com#tuic"
SS_LEGACY = "ss://" + b64("aes-256-gcm:pa:ss@1.2.3.4:8388") + "#legacy"
SS_SIP002 = "ss://" + b64("aes-256-gcm:password") + "@1.2.3.4:8388#sip002"
SS_PLAIN = "ss://aes-256-gcm:password@1.2.3.4:8388#plain"
SSR = "ssr://" + b64url(
    "1.2.3.4:8388:auth_aes128_md5:aes-256-cfb:tls1.2_ticket_auth:cGFzcw/?remarks=bmFtZQ&group=Z3JvdXA"
)


def test_endpoint_of_every_protocol() -> None:
    expected = {
        "vmess": ("1.2.3.4", 443, "vmess"),
        "vless": ("1.2.3.4", 443, "vless"),
        "vless-reality": ("5.6.7.8", 443, "vless"),
        "trojan": ("1.2.3.4", 443, "trojan"),
        "hysteria": ("1.2.3.4", 443, "hysteria"),
        "hysteria2-alias": ("1.2.3.4", 8443, "hy2"),
        "tuic": ("1.2.3.4", 443, "tuic"),
        "ss-legacy": ("1.2.3.4", 8388, "ss"),
        "ss-sip002": ("1.2.3.4", 8388, "ss"),
        "ss-plain": ("1.2.3.4", 8388, "ss"),
        "ssr": ("1.2.3.4", 8388, "ssr"),
    }
    links = {
        "vmess": VMESS,
        "vless": VLESS,
        "vless-reality": VLESS_REALITY,
        "trojan": TROJAN,
        "hysteria": HYSTERIA,
        "hysteria2-alias": HY2,
        "tuic": TUIC,
        "ss-legacy": SS_LEGACY,
        "ss-sip002": SS_SIP002,
        "ss-plain": SS_PLAIN,
        "ssr": SSR,
    }
    for name, link in links.items():
        got = extract.endpoint_of(link)
        assert got == expected[name], f"{name}: {got!r} != {expected[name]!r}"

    assert extract.endpoint_of("vmess://not-base64-at-all!!") is None
    assert extract.endpoint_of("vless://noport") is None
    assert extract.endpoint_of("http://example.com") is None
    assert extract.endpoint_of("") is None
    assert extract.endpoint_of(None) is None  # bogus type must not raise
    print(f"  endpoint_of: {len(links)} protocols + null cases OK")


def test_ipv6_and_hostport() -> None:
    link = f"vless://{UUID}@[2001:db8::1]:8443?type=tcp#v6"
    assert extract.endpoint_of(link) == ("2001:db8::1", 8443, "vless")
    assert extract.format_hostport("2001:db8::1", 8443) == "[2001:db8::1]:8443"
    assert extract.format_hostport("1.2.3.4", 443) == "1.2.3.4:443"
    print("  ipv6 endpoint + hostport OK")


def test_ss_credentials() -> None:
    info = extract.parse_link(SS_LEGACY)
    assert info["method"] == "aes-256-gcm"
    assert info["password"] == "pa:ss"

    info = extract.parse_link(SS_SIP002)
    assert info["method"] == "aes-256-gcm"
    assert info["password"] == "password"

    info = extract.parse_link(SSR)
    assert info["method"] == "aes-256-cfb"
    assert info["password"] == "pass"  # base64 of "pass"
    print("  ss/ssr credentials (legacy, SIP002, ssr base64 password) OK")


def test_dedupe_ignores_display_name() -> None:
    pairs = [
        ("vmess", VMESS, vmess_link("completely different")),
        ("vless", VLESS, VLESS.split("#")[0] + "#other%20label"),
        (
            "vless-reality",
            VLESS_REALITY,
            VLESS_REALITY.split("#")[0] + "#renamed",
        ),
        ("trojan", TROJAN, TROJAN.split("#")[0] + "#renamed"),
        ("hysteria2", HY2, HY2.split("#")[0] + "#renamed"),
        ("tuic", TUIC, TUIC.split("#")[0] + "#renamed"),
        ("ss-sip002", SS_SIP002, SS_SIP002.split("#")[0] + "#renamed"),
        ("ss-plain", SS_PLAIN, SS_PLAIN.split("#")[0] + "#renamed"),
        ("ssr", SSR, extract.rename_config(SSR, "ssr renamed")),
    ]
    for name, left, right in pairs:
        assert right, f"{name}: could not build the renamed twin"
        assert extract.canonical_key(left) == extract.canonical_key(right), (
            f"{name}: display name leaked into the key\n"
            f"   {extract.canonical_key(left)}\n   {extract.canonical_key(right)}"
        )
    print(f"  dedupe identity across differing names: {len(pairs)} protocols OK")


def test_identity_discriminates() -> None:
    base = f"vless://{UUID}@1.2.3.4:443?type=ws&security=tls&sni=h.example.com#a"
    other_host = f"vless://{UUID}@1.2.3.5:443?type=ws&security=tls&sni=h.example.com#a"
    other_port = f"vless://{UUID}@1.2.3.4:8443?type=ws&security=tls&sni=h.example.com#a"
    other_uuid = f"vless://99999999-2222-3333-4444-555555555555@1.2.3.4:443?type=ws&security=tls&sni=h.example.com#a"
    other_net = f"vless://{UUID}@1.2.3.4:443?type=grpc&security=tls&sni=h.example.com#a"
    other_sni = f"vless://{UUID}@1.2.3.4:443?type=ws&security=tls&sni=x.example.com#a"
    keys = {
        extract.canonical_key(base),
        extract.canonical_key(other_host),
        extract.canonical_key(other_port),
        extract.canonical_key(other_uuid),
        extract.canonical_key(other_net),
        extract.canonical_key(other_sni),
    }
    assert len(keys) == 6, f"identity collapsed distinct configs: {keys}"
    # `type=tcp` and a missing `type` are the same transport
    implicit_tcp = f"vless://{UUID}@1.2.3.4:443?security=tls&sni=h.example.com#a"
    explicit_tcp = f"vless://{UUID}@1.2.3.4:443?type=tcp&security=tls&sni=h.example.com#a"
    assert extract.canonical_key(implicit_tcp) == extract.canonical_key(explicit_tcp)
    print("  identity discriminates host/port/uuid/network/sni, normalizes tcp OK")


def test_key_shape() -> None:
    assert extract.canonical_key(VLESS) == f"vless|1.2.3.4|443|{UUID}|ws|h.example.com"
    assert extract.canonical_key(SS_PLAIN) == "ss|1.2.3.4|8388|aes-256-gcm|password"
    assert extract.canonical_key(SSR) == "ssr|1.2.3.4|8388|aes-256-cfb|pass"
    assert extract.canonical_key(TUIC) == f"tuic|1.2.3.4|443|{UUID}:tpw|tcp|h.example.com"
    # unparsable input still yields a deterministic, name-independent key
    assert extract.canonical_key("vless://broken#name") == extract.canonical_key("vless://broken#other")
    print("  canonical_key field layout matches the contract OK")


def test_unwrap_markdown_url() -> None:
    assert extract.unwrap_markdown_url("https://a/b") == "https://a/b"
    assert extract.unwrap_markdown_url("[label](https://a/b)") == "https://a/b"
    assert extract.unwrap_markdown_url("  `https://a/b`  ") == "https://a/b"
    assert extract.unwrap_markdown_url("<https://a/b>") == "https://a/b"
    assert extract.unwrap_markdown_url('"https://a/b"') == "https://a/b"
    assert extract.unwrap_markdown_url(None) == ""
    print("  unwrap_markdown_url OK")


def test_decode_base64_loose() -> None:
    assert extract.decode_base64_loose(b64("hello world")) == "hello world"
    assert extract.decode_base64_loose(b64("hello world").rstrip("=")) == "hello world"
    assert extract.decode_base64_loose(b64url("a?b/c")) == "a?b/c"
    assert extract.decode_base64_loose("  " + b64("spaces") + "  ") == "spaces"
    assert extract.decode_base64_loose("") is None
    assert extract.decode_base64_loose("!!!") is None
    assert extract.decode_base64_loose(None) is None
    print("  decode_base64_loose (padded/unpadded/urlsafe/whitespace/junk) OK")


def test_extract_links() -> None:
    blob = "\n".join(
        [
            "# a comment",
            "",
            VLESS,
            f"- [link]({TROJAN})",
            "garbage text without links",
            b64(HY2),  # per-line base64
        ]
    )
    links = extract.extract_links(blob)
    assert len(links) == 3, links
    assert links[0] == VLESS
    assert links[1] == TROJAN
    assert links[2] == HY2

    # a whole base64 subscription body
    whole = b64("\n".join([VLESS, TROJAN, SSR]))
    links = extract.extract_links(whole)
    assert len(links) == 3, links
    assert {extract.endpoint_of(link)[2] for link in links} == {"vless", "trojan", "ssr"}

    # junk, empty and unsupported lines are ignored, not crashed on
    assert extract.extract_links("") == []
    assert extract.extract_links("no links here at all") == []
    assert extract.extract_links(None) == []
    assert extract.extract_links("https://example.com/path") == []
    print("  extract_links (plain / markdown / per-line b64 / whole blob / junk) OK")


def test_rename_config() -> None:
    name = "mwri 🇩🇪 🧘🏽 1"

    renamed = extract.rename_config(VLESS, name)
    assert renamed and renamed.startswith(VLESS.split("#")[0])
    assert extract.endpoint_of(renamed) == extract.endpoint_of(VLESS)
    assert extract.canonical_key(renamed) == extract.canonical_key(VLESS)

    renamed = extract.rename_config(VMESS, name)
    assert extract.canonical_key(renamed) == extract.canonical_key(VMESS)
    payload = json.loads(extract.decode_base64_loose(renamed[len("vmess://") :]))
    assert payload["ps"] == name, payload.get("ps")

    renamed = extract.rename_config(SSR, name)
    assert extract.canonical_key(renamed) == extract.canonical_key(SSR)
    decoded = extract.decode_base64_loose(renamed[len("ssr://") :])
    assert "remarks=" in decoded
    assert extract.rename_config(SSR, "name").startswith("ssr://")

    for link in (TROJAN, HY2, SS_PLAIN, SS_SIP002, SS_LEGACY, TUIC, HYSTERIA):
        renamed = extract.rename_config(link, name)
        assert renamed, link
        assert extract.canonical_key(renamed) == extract.canonical_key(link)

    assert extract.rename_config("not a link", name) is None
    assert extract.rename_config(VLESS, "") is None
    assert extract.rename_config(VLESS, None) is None
    print("  rename_config keeps identity for vmess/ssr/url forms OK")


def test_parse_link_fields() -> None:
    info = extract.parse_link(VLESS_REALITY)
    assert info["security"] == "reality"
    assert info["reality_pbk"] == "abcdefghijklmnop"
    assert info["reality_sid"] == "0a1b2c3d"
    assert info["fingerprint"] == "chrome"
    assert info["flow"] == "xtls-rprx-vision"
    assert info["tls"] is True

    info = extract.parse_link(vmess_link("x", sni="<nil>", host=""))
    assert info["sni"] == "", "junk upstream SNI must be dropped"
    assert info["alter_id"] == 0
    assert info["network"] == "ws"
    assert info["path"] == "/ws"

    # ... and it falls back to the Host header when that is all we have.
    info = extract.parse_link(vmess_link("x", sni="<nil>"))
    assert info["sni"] == "h.example.com"
    print("  parse_link exposes reality/fp/flow and drops junk SNI OK")


def main() -> int:
    tests = [
        test_endpoint_of_every_protocol,
        test_ipv6_and_hostport,
        test_ss_credentials,
        test_dedupe_ignores_display_name,
        test_identity_discriminates,
        test_key_shape,
        test_unwrap_markdown_url,
        test_decode_base64_loose,
        test_extract_links,
        test_rename_config,
        test_parse_link_fields,
    ]
    print(f"test_extract: {len(tests)} test functions")
    for test in tests:
        test()
    print(f"OK — test_extract ({len(tests)}/{len(tests)} passed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
