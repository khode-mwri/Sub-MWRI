#!/usr/bin/env python3
"""Sub-MWRI orchestrator (owner: core).

Pipeline: extract -> dedupe (canonical_key) -> geo -> probe (Iran) -> order ->
artifacts -> publish -> README.

Ordering (no randomness, ever):
    1. alive (measured OK) before unknown (never measured) before dead (failed),
    2. faster `ms` first,
    3. stable tie-break by (country_code, host, port).

Names: ``"mwri {flag} 🧘🏽 {n}"`` — the flag is omitted when the country is unknown.
Runs that would publish fewer than ``MIN_TOTAL_CONFIGS`` exit non-zero and publish
nothing, so a client never pulls an empty or broken subscription.

CLI (for humans; CI runs it with no arguments):
    python src/main.py                 # real run: probe, publish, rewrite README
    python src/main.py --dry-run       # no publish, no README, no state writes
    python src/main.py --out-dir tmp/  # also drop the artifacts on disk
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:  # `python src/main.py` and `python -m src.main`
    sys.path.insert(0, str(SRC_DIR))

try:
    import requests
except ImportError:  # pragma: no cover - the single allowed dependency
    requests = None  # type: ignore[assignment]

import config
import extract
import formats
import geo

# Collaborator modules. Imported defensively so this file still compiles and its
# pure helpers stay testable without them; a real run *requires* both, and says so.
try:
    import health
except Exception as _exc:  # noqa: BLE001 - absent or broken module must not crash import
    health = None  # type: ignore[assignment]
    _HEALTH_IMPORT_ERROR: str = f"{type(_exc).__name__}: {_exc}"
else:
    _HEALTH_IMPORT_ERROR = ""

try:
    import publish
except Exception as _exc:  # noqa: BLE001
    publish = None  # type: ignore[assignment]
    _PUBLISH_IMPORT_ERROR: str = f"{type(_exc).__name__}: {_exc}"
else:
    _PUBLISH_IMPORT_ERROR = ""

HEALTH_STATE = Path("state/health.json")
README_PATH = ROOT_DIR / "README.md"
UNKNOWN_COUNTRY = "XX"
MAX_CONSECUTIVE_FAILURES = 3
MISSING_MS = 10**9
USER_AGENT = "MWRI-Sub-Builder/2.0"
SOURCE_DELAY = 1.0  # seconds between source fetches: be polite to raw.githubusercontent

TRAILING = " \t\r\n"


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #


def log(message: str) -> None:
    print(message, flush=True)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path) -> dict:
    """Read a JSON object; any problem yields {}. Read-only, never raises."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_alive(entry: dict | None) -> bool:
    if health is not None:
        try:
            return bool(health.is_alive(entry))
        except Exception:
            pass
    return bool(isinstance(entry, dict) and entry.get("ok"))


def _country_code(entry: dict) -> str:
    country = entry.get("country") or {}
    code = str(country.get("code") or "").strip().upper()
    return code if len(code) == 2 else UNKNOWN_COUNTRY


# --------------------------------------------------------------------------- #
# 1. extract
# --------------------------------------------------------------------------- #


def fetch_source(session, url: str) -> str:
    """One conditional-friendly GET. Raises on HTTP trouble (caller logs it)."""
    if session is None:
        raise RuntimeError("requests is not installed")

    response = session.get(url, timeout=config.TIMEOUT)
    response.raise_for_status()
    # raw.githubusercontent serves UTF-8; honour an explicit charset when given.
    if not response.encoding or response.encoding.lower() in ("iso-8859-1", "ascii"):
        response.encoding = "utf-8"
    return response.text


def collect_links(session) -> tuple[list[str], dict[str, int]]:
    """Fetch every source; return (links in source order, per-source counts)."""
    links: list[str] = []
    per_source: dict[str, int] = {}

    for index, source in enumerate(config.SOURCES):
        url = extract.unwrap_markdown_url(source)
        try:
            text = fetch_source(session, url)
        except Exception as exc:  # noqa: BLE001 - one dead source must not stop the run
            log(f"[!] source failed: {url} -> {type(exc).__name__}: {exc}")
            per_source[url] = 0
            continue

        found = extract.extract_links(text)
        per_source[url] = len(found)
        links.extend(found)
        log(f"[+] {url} -> {len(found)} link(s)")

        if index + 1 < len(config.SOURCES):
            time.sleep(SOURCE_DELAY)

    return links, per_source


def build_entries(links: list[str]) -> list[dict]:
    """Parse links, dedupe by canonical identity, keep the first occurrence."""
    entries: list[dict] = []
    seen: set[str] = set()
    duplicates = 0
    unparsable = 0

    for raw in links:
        info = extract.parse_link(raw)
        if not info:
            unparsable += 1
            continue

        key = extract.canonical_key(raw)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)

        scheme = info["scheme"]
        uuid = info.get("user") or ""
        password = info.get("password") or ""
        if scheme in ("trojan", "hysteria", "hy2") and not password:
            # URL form: `scheme://password@host:port`
            password, uuid = uuid, ""

        entry = {
            "link": extract.clean_link(raw),
            "key": key,
            "scheme": scheme,
            "host": info["host"],
            "port": int(info["port"]),
            "uuid": uuid,
            "password": password,
            "method": info.get("method") or "",
            "network": info.get("network") or "tcp",
            "tls": bool(info.get("tls")),
            "sni": info.get("sni") or "",
            "host_header": info.get("host_header") or "",
            "path": info.get("path") or "/",
            "flow": info.get("flow") or "",
            "service_name": info.get("service_name") or "",
            "alter_id": int(info.get("alter_id") or 0),
            "insecure": bool(info.get("insecure")),
            "security": info.get("security") or "",
            "fingerprint": info.get("fingerprint") or "",
            "reality_pbk": info.get("reality_pbk") or "",
            "reality_sid": info.get("reality_sid") or "",
            "hostport": extract.format_hostport(info["host"], info["port"]),
            "country": None,
            "health": None,
            "name": "",
        }
        entries.append(entry)

    log(
        f"[=] {len(links)} extracted -> {len(entries)} unique "
        f"({duplicates} duplicate(s), {unparsable} unparsable dropped)"
    )
    return entries


# --------------------------------------------------------------------------- #
# 2. geo
# --------------------------------------------------------------------------- #


def attach_countries(entries: list[dict]) -> dict[str, dict | None]:
    """Resolve a country for every endpoint host (cached, batched, never raises)."""
    hosts = sorted({entry["host"] for entry in entries})
    resolved: dict[str, dict | None] = {}

    if hasattr(geo, "prefetch"):
        try:
            resolved.update(geo.prefetch(hosts) or {})
        except Exception as exc:  # noqa: BLE001
            log(f"[!] geo.prefetch failed: {type(exc).__name__}: {exc}")

    # Every host still goes through country_for (contract), which hits the cache
    # that prefetch just filled and only requests what is genuinely missing.
    for host in hosts:
        if resolved.get(host):
            continue
        try:
            resolved[host] = geo.country_for(host)
        except Exception:  # noqa: BLE001 - country_for already refuses to raise
            resolved[host] = None

    try:
        geo.save()
    except Exception:
        pass

    for entry in entries:
        entry["country"] = resolved.get(entry["host"])

    known = sum(1 for entry in entries if entry.get("country"))
    log(f"[=] geo: {known}/{len(entries)} config(s) geo-located ({len(hosts)} host(s))")
    return resolved


# --------------------------------------------------------------------------- #
# 3. health
# --------------------------------------------------------------------------- #


def attach_health(entries: list[dict]) -> dict[str, dict]:
    """Probe the endpoint host:ports from inside Iran; attach measurements."""
    hostports = sorted({entry["hostport"] for entry in entries})

    if not hostports:
        return {}

    if health is None:
        log(
            "[!] src/health.py is unavailable "
            f"({_HEALTH_IMPORT_ERROR or 'not found'}) — liveness filtering is OFF, "
            "the published set is UNVERIFIED"
        )
        return {}

    try:
        table = health.probe(
            hostports, config.HEALTH_BUDGET_PER_RUN, HEALTH_STATE
        ) or {}
    except Exception as exc:  # noqa: BLE001 - probe is meant to never raise
        log(f"[!] health.probe failed: {type(exc).__name__}: {exc}")
        table = {}

    if not isinstance(table, dict):
        table = {}

    # health.py keeps the consecutive-failure counter itself; this read-only
    # fallback covers a health module that does not, without ever writing state/.
    previous = _read_json(HEALTH_STATE).get("entries")
    previous = previous if isinstance(previous, dict) else {}

    for entry in entries:
        measurement = table.get(entry["hostport"])
        entry["health"] = measurement if isinstance(measurement, dict) else None
        entry["prev_failures"] = _previous_failures(previous.get(entry["hostport"]))

    alive = sum(1 for entry in entries if _is_alive(entry.get("health")))
    measured = sum(1 for entry in entries if entry.get("health"))
    log(
        f"[=] health: {measured}/{len(entries)} config(s) measured, "
        f"{alive} alive from Iran ({len(hostports)} host:port, "
        f"budget {config.HEALTH_BUDGET_PER_RUN}/run)"
    )
    return table


def _previous_failures(previous_entry) -> int:
    """Consecutive-failure count from a persisted health entry (or a bare int)."""
    if isinstance(previous_entry, bool):
        return 0
    if isinstance(previous_entry, int):
        return max(0, previous_entry)
    try:
        return max(0, int((previous_entry or {}).get("failures") or 0))
    except (AttributeError, TypeError, ValueError):
        return 0


def failure_count(entry: dict) -> int:
    """Consecutive failure count for one entry.

    Prefers the counter maintained by src/health.py; otherwise derives it from
    the previously persisted count plus this run's measurement.
    """
    measurement = entry.get("health")
    if not isinstance(measurement, dict):
        return 0

    raw = measurement.get("failures")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, raw)
    if _is_alive(measurement):
        return 0
    return _previous_failures(entry.get("prev_failures")) + 1


# --------------------------------------------------------------------------- #
# 4. order + filter + name
# --------------------------------------------------------------------------- #


def _rank(entry: dict) -> int:
    """Three-tier rank: 0 alive, 1 unknown (never measured), 2 dead.

    "Unknown" means there is no health entry at all, or the entry carries no
    ``at`` stamp (so we cannot say when — or whether — it was measured).  Such a
    row might work, so it must outrank a row we know to be dead.
    """
    measurement = entry.get("health")
    if not isinstance(measurement, dict):
        return 1
    if not measurement.get("at"):
        return 1
    return 0 if _is_alive(measurement) else 2


def order_entries(entries: list[dict]) -> list[dict]:
    """alive first, then unknown, then dead; faster `ms`; ties (country, host, port).

    Ranking is deterministic and non-mutating (a new list is returned; the input
    list and its dicts are left untouched), so a client's list never shuffles
    between runs.
    """

    def sort_key(entry: dict):
        measurement = entry.get("health")
        ms = measurement.get("ms") if isinstance(measurement, dict) else None
        if isinstance(ms, bool) or not isinstance(ms, int) or ms < 0:
            ms = MISSING_MS
        return (
            _rank(entry),
            ms,
            _country_code(entry),
            entry.get("host") or "",
            int(entry.get("port") or 0),
        )

    return sorted(entries, key=sort_key)


def drop_unhealthy(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split into (kept, dropped-after-3-consecutive-failures)."""
    kept: list[dict] = []
    dropped: list[dict] = []
    for entry in entries:
        if failure_count(entry) >= MAX_CONSECUTIVE_FAILURES:
            dropped.append(entry)
        else:
            kept.append(entry)
    return kept, dropped


def display_name(entry: dict, index: int) -> str:
    """`"mwri 🇩🇪 🧘🏽 7"`, or `"mwri 🧘🏽 7"` when the country is unknown."""
    country = entry.get("country") or {}
    flag = str(country.get("flag") or "").strip()
    parts = [config.NAME_PREFIX]
    if flag:
        parts.append(flag)
    parts.append(config.EMOJI)
    parts.append(str(index))
    return " ".join(parts)


def rename_all(entries: list[dict]) -> list[dict]:
    """Rename in publish order (1-based); unparsable links are dropped."""
    renamed: list[dict] = []
    for entry in entries:
        candidate = display_name(entry, len(renamed) + 1)
        link = extract.rename_config(entry["link"], candidate)
        if not link:
            log(f"[!] could not rename {entry.get('scheme')}://{entry.get('host')} — dropped")
            continue
        entry = dict(entry)
        entry["name"] = candidate
        entry["link"] = link
        renamed.append(entry)
    return renamed


# --------------------------------------------------------------------------- #
# 5. artifacts
# --------------------------------------------------------------------------- #


def build_summary(published: list[dict], extracted: int) -> dict:
    """meta.json body (and the numbers the README prints)."""
    by_country: dict[str, dict] = {}
    by_protocol: dict[str, int] = {}

    for entry in published:
        code = _country_code(entry)
        country = entry.get("country") or {}
        bucket = by_country.setdefault(
            code,
            {
                "name": country.get("name") or ("Unknown" if code == UNKNOWN_COUNTRY else code),
                "flag": country.get("flag") or "",
                "count": 0,
            },
        )
        bucket["count"] += 1
        by_protocol[entry["scheme"]] = by_protocol.get(entry["scheme"], 0) + 1

    return {
        "generated_at": _now_iso(),
        "total": len(published),
        "alive": sum(1 for entry in published if _is_alive(entry.get("health"))),
        # denominator for the health bar: how many rows carry a real measurement
        "measured": sum(
            1 for entry in published if (entry.get("health") or {}).get("at")
        ),
        "extracted": extracted,
        "by_country": dict(sorted(by_country.items())),
        "by_protocol": dict(sorted(by_protocol.items())),
    }


def build_artifacts(published: list[dict], summary: dict) -> dict[str, str]:
    """Every artifact the contract lists, keyed by branch-relative path."""
    files: dict[str, str] = {}

    plain = formats.to_plain([entry["link"] for entry in published])
    files["all.txt"] = plain
    files["all_b64.txt"] = formats.to_base64(plain)

    by_country: dict[str, list[dict]] = {}
    by_protocol: dict[str, list[dict]] = {}
    for entry in published:
        by_country.setdefault(_country_code(entry), []).append(entry)
        by_protocol.setdefault(entry["scheme"], []).append(entry)

    for code in sorted(by_country):
        files[f"country/{code}.txt"] = formats.to_plain(
            [entry["link"] for entry in by_country[code]]
        )

    for scheme in sorted(by_protocol):
        files[f"protocol/{scheme}.txt"] = formats.to_plain(
            [entry["link"] for entry in by_protocol[scheme]]
        )

    files["clash.yaml"] = formats.to_clash_yaml(published)
    files["singbox.json"] = formats.to_singbox_json(published)
    files["meta.json"] = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    return files


# --------------------------------------------------------------------------- #
# 6. README
# --------------------------------------------------------------------------- #


def _badge(label: str, message, color: str = "blue") -> str:
    def escape(value) -> str:
        text = str(value)
        return text.replace("-", "--").replace("_", "__").replace(" ", "_")

    return f"https://img.shields.io/badge/{escape(label)}-{escape(message)}-{color}"


def _times(iso_stamp: str) -> tuple[str, str, str]:
    """(date, utc clock, Tehran clock) from the meta timestamp."""
    try:
        moment = datetime.strptime(str(iso_stamp), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except Exception:
        return (str(iso_stamp), "", "")

    tehran = moment + timedelta(hours=3, minutes=30)  # Iran has no DST since 2022
    return (moment.strftime("%Y-%m-%d"), moment.strftime("%H:%M UTC"), tehran.strftime("%H:%M"))


def _promise_paragraph(summary: dict) -> str:
    """One honest sentence about the Iran probe, for the README headline.

    A cold start has measured nothing yet, so promising "only what works is
    published" would be false; say that the probe is filling in instead.
    """
    alive = int(summary.get("alive") or 0)
    measured = int(summary.get("measured") or 0)
    total = int(summary.get("total") or 0)
    if measured <= 0 or alive <= 0:
        return (
            "سنجش از داخل ایران در حال انجام است (بودجهٔ هر اجرا محدود است، پس "
            "چند اجرا طول می‌کشد)؛ تا آن زمان همهٔ کاندیدها با ترتیب پایدار منتشر می‌شوند."
        )
    return (
        f"<b>{alive}</b> کانفیگ از <b>{measured}</b> کاندید سنجیده‌شده زنده بود؛ "
        f"بقیه ({max(0, total - alive)}) حذف یا به انتهای لیست منتقل شده‌اند."
    )


def build_readme(summary: dict, urls: dict[str, str]) -> str:
    total = int(summary.get("total") or 0)
    alive = int(summary.get("alive") or 0)
    measured = int(summary.get("measured") or 0)
    by_country = summary.get("by_country") or {}
    by_protocol = summary.get("by_protocol") or {}
    date, utc_clock, tehran_clock = _times(summary.get("generated_at") or "")
    site = urls.get("site") or ""
    all_b64 = urls.get("all_b64.txt") or ""
    all_plain = urls.get("all.txt") or ""

    lines: list[str] = [
        "# Sub-MWRI",
        "",
        '<p align="center">',
        f'  <img alt="total" src="{_badge("configs", total, "blue")}">',
        f'  <img alt="alive" src="{_badge("alive in Iran", alive if alive else "measuring", "brightgreen" if alive else "yellow")}">',
        f'  <img alt="countries" src="{_badge("countries", len(by_country), "orange")}">',
        f'  <img alt="updated" src="{_badge("updated", date, "blueviolet")}">',
        "</p>",
        "",
        '<p align="center" dir="rtl">',
        "  کانفیگ‌هایی که <b>از داخل ایران</b> سنجیده می‌شوند؛ مرتب‌شده بر اساس سرعت،",
        f"  با نام و پرچم کشور. {_promise_paragraph(summary)}",
        "</p>",
        "",
        "---",
        "",
        "## 📥 Subscriptions",
        "",
        "| What | Link |",
        "| --- | --- |",
        f"| **Base64** (most clients) | `{all_b64}` |",
        f"| Plain text | `{all_plain}` |",
    ]

    if urls.get("clash.yaml"):
        lines.append(f"| Clash Meta / Mihomo | `{urls['clash.yaml']}` |")
    if urls.get("singbox.json"):
        lines.append(f"| sing-box | `{urls['singbox.json']}` |")
    if site:
        lines.append(f"| GitHub Pages | [{site}]({site}) |")

    lines.extend(
        [
            "",
            "```text",
            all_b64,
            "```",
            "",
            "---",
            "",
            "## 📊 Live numbers",
            "",
            f"- **Published configs:** `{total}`",
            f"- **Alive from Iran:** `{alive}`" + (f" of `{measured}` measured" if measured else " (probe in progress)"),
            f"- **Countries:** `{len(by_country)}`",
            f"- **Protocols:** `{len(by_protocol)}`",
            f"- **Extracted before filtering:** `{summary.get('extracted') or 0}`",
            f"- **Last update:** `{date} {utc_clock}` ({tehran_clock} Tehran)",
            "",
            "---",
            "",
            "## 🌍 By country",
            "",
            "| | Country | Configs | Subscription |",
            "| --- | --- | --- | --- |",
        ]
    )

    ordered_countries = sorted(
        by_country.items(),
        key=lambda item: (-int(item[1].get("count") or 0), item[0]),
    )
    for code, info in ordered_countries:
        name = info.get("name") or code
        flag = info.get("flag") or "🏳️"
        url = urls.get(f"country/{code}.txt") or ""
        lines.append(f"| {flag} | {name} (`{code}`) | `{int(info.get('count') or 0)}` | `{url}` |")

    if not ordered_countries:
        lines.append("| | _none yet_ | `0` | |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 🧩 By protocol",
            "",
            "| Protocol | Configs | Subscription |",
            "| --- | --- | --- |",
        ]
    )

    for scheme, count in sorted(by_protocol.items(), key=lambda item: (-int(item[1]), item[0])):
        url = urls.get(f"protocol/{scheme}.txt") or ""
        lines.append(f"| `{scheme}` | `{int(count)}` | `{url}` |")

    if not by_protocol:
        lines.append("| _none yet_ | `0` | |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## ⚙️ How it works",
            "",
            "1. **Extract** — every link from the sources below, deduped by identity"
            " (`scheme|host|port|uuid|network|sni`), never by display name.",
            "2. **Geo** — each endpoint host is resolved to a country"
            " (ip-api.com, 30-day cache in `state/geo.json`).",
            f"3. **Health** — TCP reachability measured from real Iranian nodes"
            f" (check-host.net), at most `{config.HEALTH_BUDGET_PER_RUN}` hosts per run.",
            "   A host that fails 3 measurements in a row is dropped.",
            "4. **Order** — alive first, then lowest latency, then `(country, host, port)`."
            " Deterministic: a client's list never shuffles between runs.",
            f"5. **Publish** — everything lands on the `{config.OUTPUT_BRANCH}` orphan branch,"
            " force-pushed as one commit, so this repository never grows.",
            f"6. **Fail loud** — fewer than `{config.MIN_TOTAL_CONFIGS}` configs means the run"
            " exits non-zero and publishes nothing.",
            "",
            "Names look like:",
            "",
            "```text",
            f"{config.NAME_PREFIX} 🇩🇪 {config.EMOJI} 1",
            f"{config.NAME_PREFIX} 🇩🇪 {config.EMOJI} 2",
            f"{config.NAME_PREFIX} {config.EMOJI} 3",
            "```",
            "",
            "(the flag is omitted when the country is unknown)",
            "",
            "---",
            "",
            "## ⚡ Run locally",
            "",
            "```bash",
            "pip install -r requirements.txt",
            "python src/main.py",
            "```",
            "",
            "`MWRI_OFFLINE=1` makes the health probe a no-op (no network);"
            " `--dry-run` never publishes.",
            "",
            "---",
            "",
            "## 🛠 Sources",
            "",
            "```text",
        ]
    )

    lines.extend(config.SOURCES)
    lines.extend(
        [
            "```",
            "",
            "---",
            "",
            f"<sub>Generated {date} {utc_clock} by `src/main.py` · code on `main`,"
            f" artifacts on `{config.OUTPUT_BRANCH}`.</sub>",
            "",
        ]
    )

    return "\n".join(lines)


def write_readme(summary: dict, urls: dict[str, str], path: Path | None = None) -> Path:
    """Rewrite README.md with real publish URLs and the live numbers."""
    target = Path(path) if path else README_PATH
    target.write_text(build_readme(summary, urls), encoding="utf-8", newline="\n")
    return target


# --------------------------------------------------------------------------- #
# 7. publish
# --------------------------------------------------------------------------- #


def _fallback_raw_url(path: str) -> str:
    return (
        f"https://raw.githubusercontent.com/{config.OWNER}/{config.REPO}"
        f"/{config.OUTPUT_BRANCH}/{path}"
    )


def _fallback_site_url() -> str:
    owner, repo = config.OWNER, config.REPO
    if repo.lower() == f"{owner.lower()}.github.io":
        return f"https://{owner}.github.io/"
    return f"https://{owner}.github.io/{repo}/"


def artifact_urls(files: dict[str, str]) -> dict[str, str]:
    """raw_url for every artifact plus the Pages URL, from publish when present."""
    urls: dict[str, str] = {}
    raw = getattr(publish, "raw_url", None) if publish is not None else None

    for path in files:
        if callable(raw):
            try:
                urls[path] = raw(path)
                continue
            except Exception:  # noqa: BLE001
                pass
        urls[path] = _fallback_raw_url(path)

    page = getattr(publish, "page_url", None) if publish is not None else None
    if callable(page):
        try:
            urls["site"] = page()
        except Exception:  # noqa: BLE001
            urls["site"] = _fallback_site_url()
    else:
        urls["site"] = _fallback_site_url()

    return urls


def publish_files(files: dict[str, str], message: str) -> str:
    if publish is None:
        raise RuntimeError(
            f"src/publish.py is unavailable ({_PUBLISH_IMPORT_ERROR or 'not found'})"
        )
    return publish.publish(files, config.OUTPUT_BRANCH, message)


def write_files(files: dict[str, str], out_dir: Path) -> None:
    for path, text in files.items():
        target = out_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    log(f"[=] wrote {len(files)} artifact(s) to {out_dir}")


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #


def _parse_args(argv: list[str]) -> dict:
    dry_run = False
    out_dir: Path | None = None

    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("--dry-run", "-n"):
            dry_run = True
        elif arg in ("--out-dir", "-o") and index + 1 < len(argv):
            index += 1
            out_dir = Path(argv[index])
        elif arg.startswith("--out-dir="):
            out_dir = Path(arg.partition("=")[2])
        elif arg in ("-h", "--help"):
            print(__doc__)
            raise SystemExit(0)
        else:
            log(f"[!] ignoring unknown argument: {arg}")
        index += 1

    return {"dry_run": dry_run, "out_dir": out_dir}


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(list(argv if argv is not None else sys.argv[1:]))
    started = time.time()

    log("== Sub-MWRI ==")
    log(f"repo: {config.OWNER}/{config.REPO} -> branch {config.OUTPUT_BRANCH}")

    if config.OWNER == "imTruck" or config.REPO == "MWRI":
        log("[!] repository still points at the old imTruck/MWRI — set GITHUB_REPOSITORY")

    session = None
    if requests is not None:
        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT})

    # 1. extract + dedupe
    links, per_source = collect_links(session)
    entries = build_entries(links)
    extracted = len(entries)

    # 2-3. geo + health
    attach_countries(entries)
    attach_health(entries)

    # 4. order, filter, name
    ordered = order_entries(entries)
    kept, dropped = drop_unhealthy(ordered)
    if dropped:
        log(f"[=] dropped {len(dropped)} host(s) with {MAX_CONSECUTIVE_FAILURES}+ failures")
    published = rename_all(kept)

    if len(published) < config.MIN_TOTAL_CONFIGS:
        log("")
        log("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        log("!! FAIL-LOUD: published set is too small — nothing was published.")
        log(f"!!   extracted : {extracted}")
        log(f"!!   alive     : {sum(1 for e in published if _is_alive(e.get('health')))}")
        log(f"!!   after drop: {len(published)}")
        log(f"!!   required  : {config.MIN_TOTAL_CONFIGS} (MIN_TOTAL_CONFIGS)")
        log("!! Clients keep the previous subscription; fix the sources/probe first.")
        log("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        return 1

    # 5. artifacts
    summary = build_summary(published, extracted)
    files = build_artifacts(published, summary)
    urls = artifact_urls(files)

    if args["out_dir"]:
        write_files(files, Path(args["out_dir"]))

    if args["dry_run"]:
        log(
            f"[dry-run] {len(files)} artifact(s), {len(published)} config(s), "
            f"{len(summary['by_country'])} country file(s); publish + README skipped"
        )
        for path in sorted(files):
            log(f"    {path:28} {len(files[path].encode('utf-8')):>7} bytes")
        return 0

    # 6. publish
    try:
        commit = publish_files(
            files,
            f"subs: {len(published)} configs "
            f"({summary['alive']} alive, {len(summary['by_country'])} countries)",
        )
    except Exception as exc:  # noqa: BLE001 - publishing is mandatory, so fail loud
        log(f"[x] publish failed: {type(exc).__name__}: {exc}")
        return 1

    log(f"[=] published {len(files)} artifact(s) at commit {commit}")

    # 7. README
    try:
        target = write_readme(summary, urls)
        log(f"[=] README rewritten: {target}")
    except Exception as exc:  # noqa: BLE001
        log(f"[!] README not rewritten: {type(exc).__name__}: {exc}")

    elapsed = time.time() - started
    log("----------------------------------------")
    log(f"published : {len(published)}")
    log(f"alive     : {summary['alive']}")
    log(f"countries : {len(summary['by_country'])}")
    log(f"protocols : {len(summary['by_protocol'])}")
    log(f"elapsed   : {elapsed:.1f}s")
    log("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
