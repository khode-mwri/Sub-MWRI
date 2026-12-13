"""Link extraction, parsing and renaming for Sub-MWRI (owner: core).

Public API (CONTRACT.md):
    unwrap_markdown_url(value) -> str
    decode_base64_loose(value) -> str | None
    extract_links(text) -> list[str]
    endpoint_of(link) -> (host, port, scheme) | None
    canonical_key(link) -> str
    rename_config(link, new_name) -> str | None

Extra helpers used by src/main.py and the tests:
    parse_link(link) -> dict | None
    format_hostport(host, port) -> str

`parse_link` is the single parser behind `endpoint_of`, `canonical_key` and
`rename_config`, so dedupe, geo and health always agree on the same host/port.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse

# Protocols we understand end to end. `hysteria2://` is an alias of `hy2://`.
SUPPORTED_SCHEMES: tuple[str, ...] = (
    "vless",
    "vmess",
    "trojan",
    "ss",
    "ssr",
    "hysteria",
    "hy2",
    "tuic",
)

_SUPPORTED_PREFIXES: tuple[str, ...] = tuple(
    f"{scheme}://" for scheme in SUPPORTED_SCHEMES
) + ("hysteria2://",)

_SCHEME_ALIASES: dict[str, str] = {
    "hysteria2": "hy2",
    "hy2": "hy2",
    "hysteria": "hysteria",
}

# Keys that only carry the display name. They never take part in identity.
_DISPLAY_PARAMS: frozenset[str] = frozenset(
    {"remarks", "remark", "ps", "name", "title", "group", "groups"}
)

_LINK_RE = re.compile(
    r"(?:vless|vmess|trojan|ssr|ss|hysteria2|hysteria|hy2|tuic)://[^\s<>\"'`|]+",
    re.IGNORECASE,
)

_TRAILING_JUNK = ")]}>\"'`.,;"

# Upstream feeds love these placeholders; they are not hostnames.
_JUNK_VALUES = frozenset({"", "<nil>", "nil", "null", "(null)", "none", "undefined", "n/a", "-"})

# Schemes whose transport is TLS by default even without a `security=` param.
_TLS_BY_DEFAULT = frozenset({"trojan", "hysteria", "hy2", "tuic"})


# --------------------------------------------------------------------------- #
# loose decoding helpers
# --------------------------------------------------------------------------- #


def unwrap_markdown_url(value: str) -> str:
    """`[label](url)` / `<url>` / `"url"` -> `url`. Never raises."""
    if not isinstance(value, str):
        return ""

    text = value.strip().strip("`").strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()

    if "](" in text:
        start = text.find("](") + 2
        end = text.rfind(")")
        if end > start:
            text = text[start:end]

    return text.strip().strip("\"'").strip()


def decode_base64_loose(value: str) -> str | None:
    """Decode (possibly urlsafe, unpadded, whitespace-laden) base64 to text."""
    if not isinstance(value, str):
        return None

    cleaned = "".join(value.split())
    if not cleaned:
        return None

    # urlsafe alphabet -> standard alphabet, then drop anything not base64.
    cleaned = cleaned.replace("-", "+").replace("_", "/").rstrip("=")
    cleaned = re.sub(r"[^A-Za-z0-9+/]", "", cleaned)
    if not cleaned:
        return None

    padding = (-len(cleaned)) % 4
    try:
        raw = base64.b64decode(cleaned + "=" * padding, validate=False)
    except Exception:
        return None

    if not raw:
        return None

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="ignore") or None
    except Exception:
        return None


def _maybe_decode_blob(text: str) -> str:
    """Return `text`, or its base64 decoding when the blob is a whole subscription."""
    stripped = text.strip()
    if not stripped:
        return stripped

    if any(prefix in stripped for prefix in _SUPPORTED_PREFIXES):
        return stripped

    decoded = decode_base64_loose(stripped)
    if decoded and any(prefix in decoded for prefix in _SUPPORTED_PREFIXES):
        return decoded

    return stripped


def _clean_link(value: str) -> str:
    """Trim whitespace and markdown/punctuation debris from a candidate link."""
    if not isinstance(value, str):
        return ""

    text = value.replace("\ufeff", "").strip()
    if not text:
        return ""

    text = unwrap_markdown_url(text)
    if "://" not in text:
        return ""

    scheme, _, rest = text.partition("://")
    scheme = scheme.strip().lower()
    rest = rest.strip()

    # Classic subscription format: `vmess://<b64>#<name>` keeps the fragment,
    # trailing sentence punctuation does not.
    rest = rest.rstrip(_TRAILING_JUNK)
    if not rest:
        return ""

    return f"{scheme}://{rest}"


# --------------------------------------------------------------------------- #
# extraction
# --------------------------------------------------------------------------- #


def extract_links(text: str) -> list[str]:
    """Pull every supported proxy link out of a subscription body."""
    if not isinstance(text, str) or not text.strip():
        return []

    body = _maybe_decode_blob(text)
    links: list[str] = []

    for raw_line in body.splitlines():
        line = raw_line.replace("\ufeff", "").strip()
        if not line:
            continue

        line = unwrap_markdown_url(line)

        # A line that *is* a link wins: fragments legitimately contain spaces and
        # non-ASCII (client display names), which a regex would truncate.
        if line.lower().startswith(_SUPPORTED_PREFIXES):
            link = _clean_link(line)
            if link:
                links.append(link)
            continue

        found = _LINK_RE.findall(line)
        if found:
            for candidate in found:
                link = _clean_link(candidate)
                if link:
                    links.append(link)
            continue

        # Per-line base64 payload (some sources base64 each line separately).
        decoded = decode_base64_loose(line)
        if decoded:
            for candidate in _LINK_RE.findall(decoded):
                link = _clean_link(candidate)
                if link:
                    links.append(link)

    return links


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #


def _get(params: dict[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = params.get(name.lower())
        if value not in (None, ""):
            return str(value)
    return default


def _params_of(query: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for key, value in urllib.parse.parse_qsl(query, keep_blank_values=True):
        key = key.strip().lower()
        if key and key not in params:
            params[key] = value
    return params


def _split_hostport(value: str) -> tuple[str, int | None]:
    """`host:port`, `[v6]:port` -> (host, port)."""
    text = (value or "").strip().strip("/")
    if not text:
        return "", None

    if text.startswith("["):
        end = text.find("]")
        if end > 0:
            host = text[1:end]
            remainder = text[end + 1 :]
            port_text = remainder[1:] if remainder.startswith(":") else ""
        else:
            return "", None
    elif text.count(":") == 1:
        host, _, port_text = text.partition(":")
    else:
        # Bare hostname/IPv6 without a port.
        return text.strip("[]").lower().rstrip("."), None

    host = host.strip().strip("[]").lower().rstrip(".")
    try:
        port = int(port_text) if port_text not in ("", None) else None
    except (TypeError, ValueError):
        port = None

    if port is not None and not (0 < port < 65536):
        port = None

    return host, port


def _as_port(value) -> int | None:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return port if 0 < port < 65536 else None


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    return text not in ("", "0", "false", "none", "no")


def _clean_sni(value) -> str:
    """Normalize an SNI / server-name value; upstream `<nil>` placeholders vanish."""
    text = str(value or "").strip().strip("[]").lower()
    if text in _JUNK_VALUES:
        return ""
    return text


def _norm_network(value) -> str:
    """Collapse transport aliases so `type=tcp` and a missing `type` are equal."""
    text = str(value or "").strip().lower()
    aliases = {
        "": "tcp",
        "none": "tcp",
        "raw": "tcp",
        "tcp": "tcp",
        "http": "h2",
        "h2": "h2",
        "h2c": "h2",
        "http/2": "h2",
        "ws": "ws",
        "websocket": "ws",
        "grpc": "grpc",
        "gun": "grpc",
        "kcp": "kcp",
        "mkcp": "kcp",
        "quic": "quic",
        "httpupgrade": "httpupgrade",
        "splithttp": "splithttp",
        "xhttp": "splithttp",
    }
    return aliases.get(text, text)


def _tls_of(params: dict[str, str], scheme: str) -> bool:
    security = _get(params, "security").strip().lower()
    if security:
        return security not in ("none", "plain", "false", "0")
    if "tls" in params:
        return _truthy(params.get("tls"))
    return scheme in _TLS_BY_DEFAULT


def _parse_url_link(scheme: str, link: str) -> dict | None:
    """`scheme://user@host:port?query#fragment` style links."""
    try:
        parts = urllib.parse.urlsplit(link)
    except ValueError:
        parts = None

    if parts is not None and parts.hostname:
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is None:
            _, port = _split_hostport(parts.netloc.rpartition("@")[2])
        host = (parts.hostname or "").strip("[]").lower().rstrip(".")
        username = urllib.parse.unquote(parts.username or "")
        password = urllib.parse.unquote(parts.password or "")
        params = _params_of(parts.query)
    else:
        scheme_text, _, rest = link.partition("://")
        rest, _, _fragment = rest.partition("#")
        rest, _, query = rest.partition("?")
        userinfo, _, hostpart = rest.rpartition("@")
        host, port = _split_hostport(hostpart)
        username, _, password = userinfo.partition(":")
        username = urllib.parse.unquote(username)
        password = urllib.parse.unquote(password)
        params = _params_of(query)

    if not host or port is None:
        return None

    tls = _tls_of(params, scheme)
    host_header = _get(params, "host")
    sni = _clean_sni(_get(params, "sni", "servername", "server_name", "peer"))
    if not sni and host_header and tls:
        sni = _clean_sni(host_header)

    insecure = _truthy(_get(params, "allowinsecure", "insecure", "skip-cert-verify"))
    network = _norm_network(_get(params, "type", "net"))
    security = _get(params, "security").strip().lower()

    return {
        "link": link,
        "scheme": scheme,
        "host": host,
        "port": port,
        "user": username,
        "password": password,
        "method": "",
        "network": network,
        "tls": tls,
        "sni": sni,
        "host_header": host_header,
        "path": _get(params, "path", default="/"),
        "flow": _get(params, "flow"),
        "service_name": _get(params, "serviceName", "service_name"),
        "alter_id": 0,
        "insecure": insecure,
        "security": security,
        "fingerprint": _get(params, "fp", "fingerprint"),
        "reality_pbk": _get(params, "pbk", "public-key", "publicKey"),
        "reality_sid": _get(params, "sid", "short-id", "shortId"),
    }


def _parse_vmess(rest: str) -> dict | None:
    """`vmess://<base64 json>` (plain JSON tolerated)."""
    payload = rest.partition("#")[0].strip()
    if not payload:
        return None

    if payload.lstrip().startswith("{"):
        text = payload
    else:
        text = decode_base64_loose(payload.partition("?")[0])
        if not text:
            return None

    try:
        data = json.loads(text)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    host = str(data.get("add") or data.get("address") or data.get("host") or "")
    host = host.strip().strip("[]").lower().rstrip(".")
    port = _as_port(data.get("port") or data.get("p"))
    if not host or port is None:
        return None

    net = _norm_network(data.get("net") or data.get("network"))
    host_header = str(data.get("host") or "")
    sni = _clean_sni(data.get("sni") or data.get("serverName") or "")
    tls = _truthy(data.get("tls")) or bool(str(data.get("tls")).lower() in ("tls", "reality", "xtls"))
    if not sni and host_header and tls:
        sni = _clean_sni(host_header)

    return {
        "link": "vmess://" + payload,
        "scheme": "vmess",
        "host": host,
        "port": port,
        "user": str(data.get("id") or data.get("uuid") or ""),
        "password": "",
        "method": "",
        "network": net,
        "tls": tls,
        "sni": sni,
        "host_header": host_header,
        "path": str(data.get("path") or "/"),
        "flow": "",
        "service_name": "",
        "alter_id": _as_port(data.get("aid") or data.get("alterId")) or 0,
        "insecure": bool(str(data.get("allowInsecure", "")).strip() in ("1", "true", "True")),
        "security": "",
        "fingerprint": str(data.get("fp") or ""),
        "reality_pbk": "",
        "reality_sid": "",
    }


def _ss_credentials(userinfo: str) -> tuple[str, str]:
    """SIP002 userinfo -> (method, password). Accepts base64 or plain text."""
    decoded = decode_base64_loose(userinfo)
    if decoded and ":" in decoded:
        method, _, password = decoded.partition(":")
        return method.strip(), password.strip()

    plain = urllib.parse.unquote(userinfo)
    if ":" in plain:
        method, _, password = plain.partition(":")
        return method.strip(), password.strip()
    return "", ""


def _parse_ss(rest: str) -> dict | None:
    """`ss://b64(method:pass@host:port)` (legacy) and SIP002 `ss://userinfo@host:port`."""
    body, _, _fragment = rest.partition("#")
    body = body.strip()
    if not body:
        return None

    plugin = ""
    if "?" in body:
        body, _, query = body.partition("?")
        plugin = _get(_params_of(query), "plugin")

    host = ""
    port: int | None = None
    method = ""
    password = ""

    if "@" in body:
        userinfo, _, hostpart = body.rpartition("@")
        method, password = _ss_credentials(userinfo)
        host, port = _split_hostport(hostpart)
    else:
        decoded = decode_base64_loose(body.strip("/"))
        if not decoded or "@" not in decoded:
            return None
        credentials, _, hostpart = decoded.rpartition("@")
        method, _, password = credentials.partition(":")
        method, password = method.strip(), password.strip()
        host, port = _split_hostport(hostpart)

    if not host or port is None or not method:
        return None

    return {
        "link": "ss://" + rest,
        "scheme": "ss",
        "host": host,
        "port": port,
        "user": "",
        "password": password,
        "method": method,
        "network": "tcp",
        "tls": False,
        "sni": "",
        "host_header": "",
        "path": plugin,
        "flow": "",
        "service_name": "",
        "alter_id": 0,
        "insecure": False,
        "fragment": "",
    }


def _parse_ssr(rest: str) -> dict | None:
    """`ssr://b64(host:port:proto:method:obfs:password/?params)`."""
    body = rest.partition("#")[0].strip()
    decoded = decode_base64_loose(body)
    if not decoded:
        return None

    core, _, query = decoded.partition("/?")
    fields = core.strip().split(":")
    if len(fields) < 6:
        return None

    host = fields[0].strip().strip("[]").lower().rstrip(".")
    port = _as_port(fields[1])
    if not host or port is None:
        return None

    method = fields[3].strip()
    password = decode_base64_loose(fields[5]) or fields[5].strip()
    params = _params_of(query)

    return {
        "link": "ssr://" + rest,
        "scheme": "ssr",
        "host": host,
        "port": port,
        "user": "",
        "password": password,
        "method": method,
        "network": "tcp",
        "tls": False,
        "sni": "",
        "host_header": "",
        "path": "",
        "flow": "",
        "service_name": "",
        "alter_id": 0,
        "insecure": False,
        "params": params,
    }


def clean_link(link: str) -> str:
    """Public alias: strip markdown/quotes/punctuation debris from a link."""
    return _clean_link(link)


def parse_link(link: str) -> dict | None:
    """Parse one proxy link into everything dedupe/geo/health/formats need."""
    if not isinstance(link, str):
        return None

    text = _clean_link(link)
    if not text or "://" not in text:
        return None

    scheme, _, rest = text.partition("://")
    scheme = scheme.strip().lower()
    scheme = _SCHEME_ALIASES.get(scheme, scheme)
    if scheme not in SUPPORTED_SCHEMES:
        return None

    try:
        if scheme == "vmess":
            return _parse_vmess(rest)
        if scheme == "ssr":
            return _parse_ssr(rest)
        if scheme == "ss":
            return _parse_ss(rest)
        return _parse_url_link(scheme, text)
    except Exception:
        return None


def endpoint_of(link: str) -> tuple[str, int, str] | None:
    """(host, port, scheme) for dedupe/geo/health. None when unparsable."""
    info = parse_link(link)
    if not info:
        return None
    try:
        return (info["host"], int(info["port"]), info["scheme"])
    except (KeyError, TypeError, ValueError):
        return None


def format_hostport(host: str, port) -> str:
    """Canonical `host:port` key used by health state (`[v6]:port` for IPv6)."""
    host = (host or "").strip().strip("[]")
    if ":" in host:  # bare IPv6
        host = f"[{host}]"
    return f"{host}:{port}"


# --------------------------------------------------------------------------- #
# identity
# --------------------------------------------------------------------------- #


def _fallback_key(link: str) -> str:
    base = str(link or "").partition("#")[0]
    return "raw|" + re.sub(r"\s+", "", base).lower()


def canonical_key(link: str) -> str:
    """Dedupe identity that deliberately ignores the display name.

    vless/trojan/vmess/tuic/hy2/hysteria:  scheme|host|port|uuid-or-password|network|sni
    ss/ssr:                                scheme|host|port|method|password
    """
    info = parse_link(link)
    if not info:
        return _fallback_key(link)

    scheme = info["scheme"]
    host = info["host"]
    port = info["port"]

    if scheme in ("ss", "ssr"):
        method = info.get("method") or ""
        password = info.get("password") or ""
        return f"{scheme}|{host}|{port}|{method}|{password}"

    credential = info.get("user") or info.get("password") or ""
    if scheme == "tuic":
        # tuic carries `uuid:password` in the userinfo; both halves are identity.
        credential = f"{info.get('user') or ''}:{info.get('password') or ''}"

    network = _norm_network(info.get("network"))
    sni = (info.get("sni") or "").lower()
    return f"{scheme}|{host}|{port}|{credential}|{network}|{sni}"


# --------------------------------------------------------------------------- #
# renaming
# --------------------------------------------------------------------------- #

_B64URL = str.maketrans("+/", "-_")


def _b64url(value: str) -> str:
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return encoded.translate(_B64URL).rstrip("=")


def rename_config(link: str, new_name: str) -> str | None:
    """Return `link` with its display name replaced. None when impossible."""
    info = parse_link(link)
    if not info:
        return None

    name = (new_name or "").strip()
    if not name:
        return None

    scheme = info["scheme"]

    if scheme == "vmess":
        return _rename_vmess(link, name)
    if scheme == "ssr":
        return _rename_ssr(link, name)

    base = _clean_link(link).partition("#")[0]
    if not base:
        return None
    return f"{base}#{urllib.parse.quote(name, safe='')}"


def _rename_vmess(link: str, name: str) -> str | None:
    rest = _clean_link(link).partition("://")[2]
    payload = rest.partition("#")[0].strip()
    if not payload:
        return None

    if payload.lstrip().startswith("{"):
        text = payload
    else:
        text = decode_base64_loose(payload.partition("?")[0])
        if not text:
            return None

    try:
        data = json.loads(text)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    data["ps"] = name
    encoded = base64.b64encode(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    return "vmess://" + encoded


def _rename_ssr(link: str, name: str) -> str | None:
    rest = _clean_link(link).partition("://")[2]
    body = rest.partition("#")[0].strip()
    decoded = decode_base64_loose(body)
    if not decoded:
        return None

    core, _, query = decoded.partition("/?")
    pairs = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(query, keep_blank_values=True)
        if key.lower() not in ("remarks", "remark")
    ]
    pairs.append(("remarks", _b64url(name)))
    payload = f"{core}/?{urllib.parse.urlencode(pairs)}" if pairs else core
    return "ssr://" + _b64url(payload)
