"""Subscription formatters for Sub-MWRI (owner: core).

Public API (CONTRACT.md):
    to_plain(links)        -> "link\\nlink\\n"
    to_base64(text)        -> base64 (one line, no padding surprises)
    to_clash_yaml(entries) -> proxies: + proxy-groups:
    to_singbox_json(entries) -> {"outbounds": [...]}

`entries` are dicts built by src/main.py:

    {"name": "mwri 🇩🇪 🧘🏽 1", "link": "...", "scheme": "vless",
     "host": "1.2.3.4", "port": 443, "uuid": "...", "password": "",
     "method": "", "network": "ws", "tls": True, "sni": "example.com",
     "host_header": "example.com", "path": "/ws", "flow": "",
     "alter_id": 0, "insecure": False, "service_name": ""}

Only vless / vmess / trojan / ss can be expressed in Clash and sing-box; every
other protocol is skipped instead of being emitted half-broken.
"""

from __future__ import annotations

import base64
import json
import re

CLASH_GROUP_NAME = "MWRI"
CLASH_PORTS = {"mixed-port": 7890, "allow-lan": False, "mode": "rule", "log-level": "info"}

FORMAT_SCHEMES: tuple[str, ...] = ("vless", "vmess", "trojan", "ss")

_SINGBOX_TYPES = {
    "vless": "vless",
    "vmess": "vmess",
    "trojan": "trojan",
    "ss": "shadowsocks",
}


# --------------------------------------------------------------------------- #
# plain / base64
# --------------------------------------------------------------------------- #


def to_plain(links: list[str]) -> str:
    """Newline separated subscription text (one link per line)."""
    if not links:
        return ""

    cleaned = [str(link).strip() for link in links if isinstance(link, str) and link.strip()]
    if not cleaned:
        return ""
    return "\n".join(cleaned) + "\n"


def to_base64(text: str) -> str:
    """UTF-8 -> single-line base64 (what `v2rayN` style clients expect)."""
    payload = (text or "").encode("utf-8")
    return base64.b64encode(payload).decode("ascii")


# --------------------------------------------------------------------------- #
# entry helpers
# --------------------------------------------------------------------------- #


def _text(entry: dict, *names: str, default: str = "") -> str:
    for name in names:
        value = entry.get(name)
        if value not in (None, ""):
            return str(value)
    return default


def _port(entry: dict) -> int | None:
    try:
        port = int(entry.get("port"))
    except (TypeError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def _network(entry: dict) -> str:
    value = _text(entry, "network", default="tcp").strip().lower()
    if value in ("", "none", "raw"):
        return "tcp"
    if value in ("http", "h2c", "http/2"):
        return "h2"
    if value in ("websocket",):
        return "ws"
    if value in ("gun",):
        return "grpc"
    return value


def _ws_opts(entry: dict) -> dict:
    opts: dict = {"path": _text(entry, "path", default="/")}
    host_header = _text(entry, "host_header")
    if host_header:
        opts["headers"] = {"Host": host_header}
    return opts


def _common_ok(entry: dict) -> bool:
    return bool(
        isinstance(entry, dict)
        and _text(entry, "name")
        and _text(entry, "host")
        and _port(entry) is not None
    )


# --------------------------------------------------------------------------- #
# Clash
# --------------------------------------------------------------------------- #


def _clash_proxy(entry: dict) -> dict | None:
    """One Clash proxy dict, or None when the protocol is not expressible."""
    if not _common_ok(entry):
        return None

    scheme = _text(entry, "scheme").lower()
    if scheme not in FORMAT_SCHEMES:
        return None

    name = _text(entry, "name")
    host = _text(entry, "host")
    port = _port(entry)
    network = _network(entry)
    tls = bool(entry.get("tls"))
    sni = _text(entry, "sni")
    insecure = bool(entry.get("insecure"))

    proxy: dict = {"name": name, "type": scheme, "server": host, "port": port}

    if scheme == "vless":
        uuid = _text(entry, "uuid", "user")
        if not uuid:
            return None
        proxy["uuid"] = uuid
        proxy["udp"] = True
        flow = _text(entry, "flow")
        if flow:
            proxy["flow"] = flow
    elif scheme == "vmess":
        uuid = _text(entry, "uuid", "user")
        if not uuid:
            return None
        proxy["uuid"] = uuid
        try:
            alter_id = int(entry.get("alter_id") or 0)
        except (TypeError, ValueError):
            alter_id = 0
        proxy["alterId"] = alter_id
        proxy["cipher"] = "auto"
        proxy["udp"] = True
    elif scheme == "trojan":
        password = _text(entry, "password", "user")
        if not password:
            return None
        proxy["password"] = password
        proxy["udp"] = True
    else:  # ss
        method = _text(entry, "method", "cipher")
        password = _text(entry, "password")
        if not method or not password:
            return None
        proxy["cipher"] = method
        proxy["password"] = password
        proxy["udp"] = True

    if scheme in ("vless", "vmess"):
        if tls:
            proxy["tls"] = True
            if sni:
                proxy["servername"] = sni
            if insecure:
                proxy["skip-cert-verify"] = True
            if _text(entry, "security").lower() == "reality":
                public_key = _text(entry, "reality_pbk")
                if public_key:
                    proxy["reality-opts"] = {"public-key": public_key}
                    short_id = _text(entry, "reality_sid")
                    if short_id:
                        proxy["reality-opts"]["short-id"] = short_id
                    proxy["client-fingerprint"] = _text(entry, "fingerprint", default="chrome")
    elif scheme == "trojan":
        if sni:
            proxy["sni"] = sni
        if insecure:
            proxy["skip-cert-verify"] = True
        proxy["tls"] = True

    if scheme != "ss":
        if network != "tcp":
            proxy["network"] = network
        if network == "ws":
            proxy["ws-opts"] = _ws_opts(entry)
        elif network == "grpc":
            service = _text(entry, "service_name")
            proxy["grpc-opts"] = {"grpc-service-name": service}
        elif network == "h2":
            opts: dict = {"path": _text(entry, "path", default="/")}
            if sni or _text(entry, "host_header"):
                opts["host"] = [sni or _text(entry, "host_header")]
            proxy["h2-opts"] = opts

    return proxy


def to_clash_yaml(entries: list[dict]) -> str:
    """Clash Meta config text with `proxies:` and one `select` group."""
    proxies = []
    names: list[str] = []
    seen: set[str] = set()

    for entry in entries or []:
        proxy = _clash_proxy(entry)
        if not proxy:
            continue
        name = proxy["name"]
        if name in seen:  # Clash refuses duplicate proxy names
            continue
        seen.add(name)
        proxies.append(proxy)
        names.append(name)

    document: dict = dict(CLASH_PORTS)
    document["proxies"] = proxies

    if names:
        document["proxy-groups"] = [
            {"name": CLASH_GROUP_NAME, "type": "select", "proxies": names}
        ]
        document["rules"] = [f"MATCH,{CLASH_GROUP_NAME}"]
    else:
        document["proxy-groups"] = []

    return "\n".join(_yaml_lines(document)) + "\n"


# --------------------------------------------------------------------------- #
# minimal YAML emitter (quotes every unsafe string -> always valid YAML)
# --------------------------------------------------------------------------- #

#: Plain YAML scalars we are willing to emit without quotes: must start with a
#: letter, so it can never be mistaken for a number, a bool, null or an indicator.
_PLAIN_SAFE = re.compile(r"^[A-Za-z][A-Za-z0-9._+/-]*$")
_YAML_RESERVED = frozenset(
    {"true", "false", "yes", "no", "on", "off", "null", "none", "y", "n", "~"}
)


def _yaml_scalar(value) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return repr(value)

    text = str(value)
    # Plain (unquoted) only where YAML cannot misread it; otherwise a JSON string,
    # which is a valid YAML double-quoted scalar (quotes, newlines, emoji safe).
    if _PLAIN_SAFE.match(text) and text.lower() not in _YAML_RESERVED:
        return text
    return json.dumps(text, ensure_ascii=False)


def _yaml_lines(value, indent: int = 0) -> list[str]:
    pad = " " * indent
    lines: list[str] = []

    if isinstance(value, dict):
        if not value:
            return [f"{pad}{{}}"]
        for key, item in value.items():
            if isinstance(item, dict):
                if item:
                    lines.append(f"{pad}{key}:")
                    lines.extend(_yaml_lines(item, indent + 2))
                else:
                    lines.append(f"{pad}{key}: {{}}")
            elif isinstance(item, list):
                if item:
                    lines.append(f"{pad}{key}:")
                    lines.extend(_yaml_lines(item, indent + 2))
                else:
                    lines.append(f"{pad}{key}: []")
            else:
                lines.append(f"{pad}{key}: {_yaml_scalar(item)}")
        return lines

    if isinstance(value, list):
        if not value:
            return [f"{pad}[]"]
        for item in value:
            if isinstance(item, dict) and item:
                block = _yaml_lines(item, indent + 2)
                block[0] = f"{pad}- {block[0][indent + 2:]}"
                lines.extend(block)
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.extend(_yaml_lines(item, indent + 2))
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return lines

    return [f"{pad}{_yaml_scalar(value)}"]


# --------------------------------------------------------------------------- #
# sing-box
# --------------------------------------------------------------------------- #


def _singbox_tls(entry: dict, server_name: str) -> dict:
    tls: dict = {"enabled": True}
    if server_name:
        tls["server_name"] = server_name
    if entry.get("insecure"):
        tls["insecure"] = True
    return tls


def _singbox_transport(entry: dict) -> dict | None:
    network = _network(entry)
    if network == "ws":
        transport: dict = {"type": "ws", "path": _text(entry, "path", default="/")}
        host_header = _text(entry, "host_header")
        if host_header:
            transport["headers"] = {"Host": host_header}
        return transport
    if network == "grpc":
        return {"type": "grpc", "service_name": _text(entry, "service_name")}
    if network == "h2":
        host = _text(entry, "host_header") or _text(entry, "sni") or _text(entry, "host")
        return {
            "type": "http",
            "host": [host] if host else [],
            "path": _text(entry, "path", default="/"),
        }
    return None


def _singbox_outbound(entry: dict) -> dict | None:
    if not _common_ok(entry):
        return None

    scheme = _text(entry, "scheme").lower()
    outbound_type = _SINGBOX_TYPES.get(scheme)
    if not outbound_type:
        return None

    outbound: dict = {
        "type": outbound_type,
        "tag": _text(entry, "name"),
        "server": _text(entry, "host"),
        "server_port": _port(entry),
    }

    sni = _text(entry, "sni")
    network = _network(entry)

    if scheme == "vless":
        uuid = _text(entry, "uuid", "user")
        if not uuid:
            return None
        outbound["uuid"] = uuid
        flow = _text(entry, "flow")
        if flow:
            outbound["flow"] = flow
        if entry.get("tls"):
            outbound["tls"] = _singbox_tls(entry, sni)
            if _text(entry, "security").lower() == "reality" and _text(entry, "reality_pbk"):
                outbound["tls"]["reality"] = {
                    "enabled": True,
                    "public_key": _text(entry, "reality_pbk"),
                    "short_id": _text(entry, "reality_sid"),
                }
                outbound["tls"]["utls"] = {
                    "enabled": True,
                    "fingerprint": _text(entry, "fingerprint", default="chrome"),
                }
    elif scheme == "vmess":
        uuid = _text(entry, "uuid", "user")
        if not uuid:
            return None
        outbound["uuid"] = uuid
        try:
            outbound["alter_id"] = int(entry.get("alter_id") or 0)
        except (TypeError, ValueError):
            outbound["alter_id"] = 0
        outbound["security"] = "auto"
        if entry.get("tls"):
            outbound["tls"] = _singbox_tls(entry, sni)
    elif scheme == "trojan":
        password = _text(entry, "password", "user")
        if not password:
            return None
        outbound["password"] = password
        outbound["tls"] = _singbox_tls(entry, sni or _text(entry, "host"))
    else:  # ss
        method = _text(entry, "method", "cipher")
        password = _text(entry, "password")
        if not method or not password:
            return None
        outbound["method"] = method
        outbound["password"] = password

    if scheme != "ss":
        transport = _singbox_transport(entry)
        if transport:
            outbound["transport"] = transport

    return outbound


def to_singbox_json(entries: list[dict]) -> str:
    """sing-box config text: protocol outbounds followed by one selector."""
    outbounds: list[dict] = []
    tags: list[str] = []
    seen: set[str] = set()

    for entry in entries or []:
        outbound = _singbox_outbound(entry)
        if not outbound:
            continue
        tag = outbound["tag"]
        if tag in seen:
            continue
        seen.add(tag)
        outbounds.append(outbound)
        tags.append(tag)

    if tags:
        outbounds.append(
            {
                "type": "selector",
                "tag": CLASH_GROUP_NAME,
                "outbounds": tags,
                "default": tags[0],
            }
        )

    return json.dumps({"outbounds": outbounds}, ensure_ascii=False, indent=2) + "\n"
