"""GeoIP country resolution for Sub-MWRI (owner: core).

Public API (CONTRACT.md):
    country_for(host) -> {"code": "DE", "name": "Germany", "flag": "🇩🇪"} | None
    country_badge(host) -> "🇩🇪" | ""

Extra helpers used by src/main.py and the tests:
    prefetch(hosts) -> dict[str, dict | None]
    flag_from_code(code) -> str
    save() -> None

Facts:
* Cache: `state/geo.json` (`host -> {code, name, flag, at, cdn}`), 30-day TTL.
* Primary source: `http://ip-api.com/batch`, POST, 100 hosts per request, a hard
  45 requests/minute ceiling -> we sleep between batches. The `as` field is requested
  too: a CDN edge IP (Cloudflare, Fastly, …) is registered in the CDN's country, not
  the server's, and labelling it «US» is the reason 57% of the list once read
  «United States». Those rows get their own bucket: code ZZ, name CDN, flag 🌐.
* A domain resolves to all of its addresses; a non-CDN address wins over a CDN one.
* Private / loopback / link-local / reserved hosts are skipped without a request.
* Every entry point is exception-proof; failures degrade to `None`.
"""

from __future__ import annotations

import ipaddress
import re
import json
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

try:  # requests is the single allowed dependency; stay importable without it
    import requests
except ImportError:  # pragma: no cover - only on a broken install
    requests = None  # type: ignore[assignment]

STATE_PATH = Path("state/geo.json")

BATCH_URL = "http://ip-api.com/batch"
BATCH_FIELDS = "status,countryCode,country,as"
#: CDN edges: the IP's country is the CDN's registry, not where the server is.
CDN_CODE = "ZZ"
CDN_NAME = "CDN"
CDN_FLAG = "🌐"
CACHE_VERSION = 2
CDN_ASNS = {
    13335: "Cloudflare",
    209242: "Cloudflare",
    395747: "Cloudflare",
    54113: "Fastly",
    20940: "Akamai",
    16625: "Akamai",
    16702: "Akamai",
    17232: "Akamai",
    60068: "CDN77",
    212238: "CDN77",
    200325: "BunnyCDN",
    202468: "ArvanCloud",
}
CDN_AS_HINTS = (
    ("cloudflare", "Cloudflare"),
    ("fastly", "Fastly"),
    ("akamai", "Akamai"),
    ("datacamp", "CDN77"),
    ("cdn77", "CDN77"),
    ("bunny", "BunnyCDN"),
    ("arvan", "ArvanCloud"),
    ("cloudfront", "CloudFront"),
    ("incapsula", "Imperva"),
    ("imperva", "Imperva"),
)
_AS_RE = re.compile(r"^\s*AS(\d+)\b\s*(.*)$", re.I)


def _cdn_provider(as_field) -> str | None:
    """Name of the CDN when this AS belongs to one, else None."""
    text = str(as_field or "").strip()
    if not text:
        return None
    match = _AS_RE.match(text)
    if match:
        asn = int(match.group(1))
        if asn in CDN_ASNS:
            return CDN_ASNS[asn]
        rest = match.group(2).lower()
    else:
        rest = text.lower()
    for hint, name in CDN_AS_HINTS:
        if hint in rest:
            return name
    return None


MAX_BATCH = 100
TTL_SECONDS = 30 * 24 * 60 * 60
MIN_REQUEST_INTERVAL = 60.0 / 45.0  # 45 req/min ceiling -> 1.33 s apart
REQUEST_TIMEOUT = 15
MAX_RETRIES = 2
NEGATIVE_TTL = 6 * 60 * 60  # do not re-ask for a host that just failed

_RESOLVED: dict[str, list[str]] = {}

_SKIP_SUFFIXES = (".local", ".localhost", ".lan", ".internal", ".invalid", ".test", ".example")

_MEM: dict[str, dict] = {}
_FAILED: dict[str, float] = {}
_LOADED = False
_DIRTY = False
_LAST_REQUEST = 0.0


# --------------------------------------------------------------------------- #
# flags
# --------------------------------------------------------------------------- #


def flag_from_code(code: str) -> str:
    """`"DE"` -> 🇩🇪 by mapping letters onto regional-indicator code points."""
    if not isinstance(code, str):
        return ""

    letters = code.strip().upper()
    if len(letters) != 2 or not all("A" <= letter <= "Z" for letter in letters):
        return ""

    return "".join(chr(0x1F1E6 + ord(letter) - ord("A")) for letter in letters)


# --------------------------------------------------------------------------- #
# host hygiene
# --------------------------------------------------------------------------- #


def _normalize_host(host) -> str:
    if not isinstance(host, str):
        return ""

    value = host.strip().lower()
    if not value:
        return ""

    if value.startswith("["):
        end = value.find("]")
        if end > 0:
            value = value[1:end]
    elif value.count(":") == 1:  # `host:port`
        value, _, _port = value.partition(":")

    return value.strip().strip("[]").rstrip(".")


def _skippable(host: str) -> bool:
    """True for hosts that must never reach the geo API (no public address)."""
    if not host or len(host) > 253 or " " in host:
        return True

    if host in ("localhost", "localhost.localdomain", "broadcasthost"):
        return True
    if host.endswith(_SKIP_SUFFIXES):
        return True

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # a DNS name: fine

    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


# --------------------------------------------------------------------------- #
# cache
# --------------------------------------------------------------------------- #


def _iso(epoch: float | None = None) -> str:
    moment = datetime.fromtimestamp(epoch if epoch is not None else time.time(), tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True

    try:
        if not STATE_PATH.exists():
            return
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return

    # version 1 had no ASN, so its countries can include CDN edges labelled US/CA.
    # Bump the version to throw that cache away once and re-resolve everything.
    try:
        version = int(raw.get("version") or 0) if isinstance(raw, dict) else 0
    except (TypeError, ValueError):
        version = 0
    if version < CACHE_VERSION:
        return

    hosts = raw.get("hosts") if isinstance(raw, dict) else None
    if not isinstance(hosts, dict):
        hosts = raw

    if not isinstance(hosts, dict):
        return

    for host, entry in hosts.items():
        if not isinstance(host, str) or not isinstance(entry, dict):
            continue
        code = str(entry.get("code") or "").strip().upper()
        if len(code) != 2:
            continue
        try:
            stamp = float(entry.get("at") or 0)
        except (TypeError, ValueError):
            stamp = 0.0
        loaded = {
            "code": code,
            "name": str(entry.get("name") or code),
            "flag": entry.get("flag") or flag_from_code(code),
            "at": stamp,
        }
        if entry.get("cdn"):
            loaded["cdn"] = str(entry.get("cdn"))
        _MEM[host.strip().lower()] = loaded


def _save() -> None:
    """Persist the cache. Best effort: a read-only FS must not kill a run."""
    global _DIRTY
    if not _DIRTY:
        return

    try:
        def _row(entry: dict) -> dict:
            row = {
                "code": entry["code"],
                "name": entry["name"],
                "flag": entry["flag"],
                "at": int(entry.get("at") or 0),
            }
            if entry.get("cdn"):
                row["cdn"] = entry["cdn"]
            return row

        payload = {
            "version": CACHE_VERSION,
            "updated_at": _iso(),
            "hosts": {host: _row(entry) for host, entry in _MEM.items()},
        }
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(STATE_PATH)
        _DIRTY = False
    except Exception:
        return


def _mark_dirty() -> None:
    global _DIRTY
    _DIRTY = True


def _fresh(entry: dict, now: float) -> bool:
    try:
        return 0 <= now - float(entry.get("at") or 0) < TTL_SECONDS
    except (TypeError, ValueError):
        return False


def _public(entry: dict) -> dict:
    """The contract shape: code/name/flag only."""
    return {"code": entry["code"], "name": entry["name"], "flag": entry["flag"]}


# --------------------------------------------------------------------------- #
# ip-api
# --------------------------------------------------------------------------- #


def _throttle() -> None:
    global _LAST_REQUEST
    wait = MIN_REQUEST_INTERVAL - (time.time() - _LAST_REQUEST)
    if wait > 0:
        time.sleep(wait)
    _LAST_REQUEST = time.time()


def _request_batch(hosts: list[str]) -> dict[str, dict]:
    """One POST /batch -> {host: {"code","name"}} for the successful rows."""
    global _LAST_REQUEST

    if requests is None or not hosts:
        return {}

    payload = [{"query": host, "fields": BATCH_FIELDS} for host in hosts]

    for attempt in range(MAX_RETRIES + 1):
        _throttle()
        try:
            response = requests.post(BATCH_URL, json=payload, timeout=REQUEST_TIMEOUT)
        except Exception:
            time.sleep(min(5.0 * (2 ** attempt), 20.0))
            continue

        if response.status_code == 429 or response.status_code >= 500:
            # Rate limited or flaky: back off, then retry.
            time.sleep(min(10.0 * (2 ** attempt), 65.0))
            continue

        if response.status_code != 200:
            return {}

        try:
            rows = response.json()
        except Exception:
            return {}

        if not isinstance(rows, list):
            return {}

        resolved: dict[str, dict] = {}
        for row, host in zip(rows, hosts):
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "").lower() != "success":
                continue
            provider = _cdn_provider(row.get("as") or row.get("asname") or "")
            if provider:
                # A CDN edge: the country belongs to the CDN, not to the server.
                resolved[host] = {
                    "code": CDN_CODE,
                    "name": CDN_NAME,
                    "flag": CDN_FLAG,
                    "cdn": provider,
                }
                continue
            code = str(row.get("countryCode") or "").strip().upper()
            if len(code) != 2:
                continue
            resolved[host] = {"code": code, "name": str(row.get("country") or code)}

        return resolved

    return {}


def _store(
    host: str,
    code: str,
    name: str,
    stamp: float,
    flag: str | None = None,
    cdn: str | None = None,
) -> dict:
    entry = {
        "code": code,
        "name": name or code,
        "flag": flag or flag_from_code(code),
        "at": stamp,
    }
    if cdn:
        entry["cdn"] = cdn
    _MEM[host] = entry
    _FAILED.pop(host, None)
    _mark_dirty()
    return entry


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #


def _resolve_ips(host: str) -> list[str]:
    """Every IP address of `host` (IPv4 first), or [].

    ip-api's free /batch endpoint answers `{"status":"fail"}` when the query is a
    hostname, so a config written with a domain ("0.02o.ccwu.cc") can never be
    geolocated without this step. All addresses are kept: a round-robin domain can
    point at a CDN edge and a real server at the same time, and the real one must
    win. Memoised per process because a config file repeats the same domains many
    times.
    """
    try:
        if host in _RESOLVED:
            return list(_RESOLVED[host])
    except Exception:
        pass
    ips: list[str] = []
    try:
        ips = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
            v4: list[str] = []
            v6: list[str] = []
            for info in infos:
                addr = info[4][0]
                if info[0] == socket.AF_INET and addr not in v4:
                    v4.append(addr)
                elif info[0] == socket.AF_INET6 and addr not in v6:
                    v6.append(addr)
            # IPv4 first: ip-api's free tier is IPv4 only
            ips = v4 + v6
        except Exception:
            ips = []
    try:
        _RESOLVED[host] = ips
    except Exception:
        pass
    return ips


def _resolve_to_ip(host: str) -> str | None:
    """Backwards-compatible single pick: the first address, or None."""
    ips = _resolve_ips(host)
    return ips[0] if ips else None


def _pick_row(rows: list[dict]) -> dict | None:
    """A real country beats a CDN edge when one host has several addresses."""
    if not rows:
        return None
    for row in rows:
        if not row.get("cdn"):
            return row
    return rows[0]


def country_for(host: str) -> dict | None:
    """Country of `host`, cached for 30 days. Never raises; None on failure."""
    try:
        normalized = _normalize_host(host)
        if not normalized or _skippable(normalized):
            return None

        _load()
        now = time.time()

        cached = _MEM.get(normalized)
        if cached and _fresh(cached, now):
            return _public(cached)

        if now - _FAILED.get(normalized, 0.0) < NEGATIVE_TTL:
            return None

        targets = _resolve_ips(normalized)
        if not targets:
            _FAILED[normalized] = time.time()
            return None
        batch = _request_batch(targets) or {}
        row = _pick_row([batch[ip] for ip in targets if batch.get(ip)])
        if not row:
            _FAILED[normalized] = time.time()
            return None

        return _public(
            _store(
                normalized,
                row["code"],
                row["name"],
                time.time(),
                flag=row.get("flag"),
                cdn=row.get("cdn"),
            )
        )
    except Exception:
        return None


def prefetch(hosts) -> dict[str, dict | None]:
    """Resolve many hosts in /batch calls of 100. Best effort, never raises.

    `country_for` alone would need one request per host; this keeps a run inside
    ip-api's 45 req/min ceiling. Both paths share the same cache.
    """
    result: dict[str, dict | None] = {}

    try:
        _load()
        now = time.time()

        pending: list[str] = []
        for host in hosts or []:
            normalized = _normalize_host(host)
            if not normalized or _skippable(normalized):
                result[normalized] = None
                continue

            cached = _MEM.get(normalized)
            if cached and _fresh(cached, now):
                result[normalized] = _public(cached)
                continue
            if now - _FAILED.get(normalized, 0.0) < NEGATIVE_TTL:
                continue
            if normalized not in pending:
                pending.append(normalized)

        # ip-api only geolocates IP literals, so resolve domain hosts first and
        # batch by unique IP. A domain may have several records: keep them all so a
        # non-CDN address can win over a CDN edge.
        host_ips: dict[str, list[str]] = {}
        by_ip: dict[str, list[str]] = {}
        for host in pending:
            ips = _resolve_ips(host)
            if not ips:
                _FAILED[host] = time.time()
                continue
            host_ips[host] = ips
            for ip in ips:
                by_ip.setdefault(ip, []).append(host)

        rows_by_ip: dict[str, dict] = {}
        unique_ips = list(by_ip)
        for start in range(0, len(unique_ips), MAX_BATCH):
            chunk = unique_ips[start : start + MAX_BATCH]
            rows_by_ip.update(_request_batch(chunk))

        stamp = time.time()
        for host, ips in host_ips.items():
            row = _pick_row([rows_by_ip[ip] for ip in ips if rows_by_ip.get(ip)])
            if not row:
                _FAILED[host] = stamp
                continue
            result[host] = _public(
                _store(
                    host,
                    row["code"],
                    row["name"],
                    stamp,
                    flag=row.get("flag"),
                    cdn=row.get("cdn"),
                )
            )

        _save()
    except Exception:
        pass

    return result


def country_badge(host: str) -> str:
    """`"🇩🇪"` when the country is known, `""` otherwise. Never raises."""
    try:
        entry = country_for(host)
        if not entry:
            return ""
        return str(entry.get("flag") or flag_from_code(entry.get("code") or ""))
    except Exception:
        return ""


def save() -> None:
    """Flush the cache to state/geo.json (called by main at the end of a run)."""
    _save()
