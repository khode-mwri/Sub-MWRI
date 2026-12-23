#!/usr/bin/env python3
"""Sub-MWRI orchestrator (owner: core).

Pipeline: extract -> dedupe (canonical_key) -> geo -> order ->
artifacts -> publish -> README.

Ordering (no randomness, ever):
    1. grouped by country (the flag in the name is the first thing a user reads),
    2. then by host and port.

    Nothing is randomised and nothing is time-dependent, so a client's list is
    identical between runs unless the sources themselves changed.

Names: ``"mwri {flag} 🧘🏽 {n}"`` — the flag is omitted when the country is unknown.
Runs that would publish fewer than ``MIN_TOTAL_CONFIGS`` exit non-zero and publish
nothing, so a client never pulls an empty or broken subscription.

CLI (for humans; CI runs it with no arguments):
    python src/main.py                 # real run: publish and rewrite README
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

try:
    import publish
except Exception as _exc:  # noqa: BLE001
    publish = None  # type: ignore[assignment]
    _PUBLISH_IMPORT_ERROR: str = f"{type(_exc).__name__}: {_exc}"
else:
    _PUBLISH_IMPORT_ERROR = ""

README_PATH = ROOT_DIR / "README.md"
UNKNOWN_COUNTRY = "XX"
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


def order_entries(entries: list[dict]) -> list[dict]:
    """Group by country, then host and port.

    Deterministic by construction: no measurement, no shuffle, no clock. A client's
    list therefore stays identical between runs unless the sources themselves change.
    """

    def sort_key(entry: dict):
        return (
            _country_code(entry),
            entry.get("host") or "",
            int(entry.get("port") or 0),
            entry.get("key") or "",
        )

    return sorted(entries, key=sort_key)


def display_name(entry: dict, index: int) -> str:
    """`"mwri 🇩🇪 🧘🏽 7"`, or `"mwri 🧘🏽 7"` when the country is unknown."""
    country = entry.get("country") or {}
    flag = str(country.get("flag") or "").strip()
    parts = [config.NAME_PREFIX]
    if flag:
        parts.append(flag)
    override = config.NAME_OVERRIDES.get(_country_code(entry))
    if override:
        parts.append(override)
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


def region_chunks(entries: list[dict]) -> list[list[dict]]:
    """The classic sub1..sub5 region split.

    sub1 Europe, sub2 Americas, sub3 Asia, sub4 limited Europe, sub5 the
    rest. Each listed country contributes at most its cap (config.CLASSIC_GROUPS)
    so Germany/Netherlands/USA cannot dominate a sub; overflow and unlisted
    countries go to sub5. Every entry lands in exactly one sub, in the
    group's country order, preserving publish order inside a country.
    """
    by_country: dict[str, list[dict]] = {}
    for entry in entries:
        by_country.setdefault(_country_code(entry), []).append(entry)

    used: set[int] = set()
    chunks: list[list[dict]] = []
    for group in config.CLASSIC_GROUPS[:-1]:
        chunk: list[dict] = []
        for code, cap in group["caps"].items():
            for entry in by_country.get(code, [])[:cap]:
                chunk.append(entry)
                used.add(id(entry))
        chunks.append(chunk)
    chunks.append([entry for entry in entries if id(entry) not in used])
    return chunks


def chunk_summary(entries: list[dict]) -> list[dict]:
    """Classic sub sizes + labels: what meta.json and the README print."""
    return [
        {
            "name": group["name"],
            "label": group["label"],
            "count": len(chunk),
            "text": f"{group['name']}.txt",
            "base64": f"{group['name']}_sub.txt",
        }
        for group, chunk in zip(config.CLASSIC_GROUPS, region_chunks(entries))
    ]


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
        "extracted": extracted,
        "chunks": chunk_summary(published),
        "by_country": dict(sorted(by_country.items())),
        "by_protocol": dict(sorted(by_protocol.items())),
    }


def build_artifacts(published: list[dict], summary: dict) -> dict[str, str]:
    """Every artifact the contract lists, keyed by branch-relative path."""
    files: dict[str, str] = {}

    links = [entry["link"] for entry in published]
    plain = formats.to_plain(links)
    files["all.txt"] = plain
    files["all_b64.txt"] = formats.to_base64(plain)

    # classic sub1..sub5: region split, plain + base64. Names renumber
    # 1..N inside each sub so a client list never jumps 330 -> 1400.
    for index, chunk in enumerate(region_chunks(published), start=1):
        chunk_links = []
        for position, entry in enumerate(chunk, start=1):
            renamed = extract.rename_config(entry["link"], display_name(entry, position))
            chunk_links.append(renamed or entry["link"])
        chunk_plain = formats.to_plain(chunk_links)
        files[f"sub{index}.txt"] = chunk_plain
        files[f"sub{index}_sub.txt"] = formats.to_base64(chunk_plain)

    # youtube sub: only countries where YouTube serves no ads, renumbered
    # 1..N like the classic subs, Albania first.
    youtube_entries = [
        entry
        for code in config.YOUTUBE_NO_ADS_COUNTRIES
        for entry in published
        if _country_code(entry) == code
    ]
    youtube_links = []
    for position, entry in enumerate(youtube_entries, start=1):
        renamed = extract.rename_config(entry["link"], display_name(entry, position))
        youtube_links.append(renamed or entry["link"])
    youtube_plain = formats.to_plain(youtube_links)
    files["youtube.txt"] = youtube_plain
    files["youtube_sub.txt"] = formats.to_base64(youtube_plain)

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


#: ZZ (CDN edge) and XX (unknown) are buckets, not countries.
BUCKET_CODES = ("ZZ", "XX")


def _real_countries(by_country: dict) -> list[tuple[str, dict]]:
    """(code, info) for actual countries only, sorted the way the table prints them."""
    return [(code, info) for code, info in (by_country or {}).items() if code not in BUCKET_CODES]


def _promise_paragraph(summary: dict) -> str:
    """One plain sentence about what the list is, for the README headline."""
    total = int(summary.get("total") or 0)
    countries = len(_real_countries(summary.get("by_country") or {}))
    protocols = len(summary.get("by_protocol") or {})
    return (
        f"<b>{total}</b> کانفیگ از <b>{countries}</b> کشور و <b>{protocols}</b> پروتکل — "
        "همه بدون تکرار."
    )


def build_readme(summary: dict, urls: dict[str, str]) -> str:
    total = int(summary.get("total") or 0)
    by_country = summary.get("by_country") or {}
    by_protocol = summary.get("by_protocol") or {}
    date, utc_clock, tehran_clock = _times(summary.get("generated_at") or "")
    country_count = len(_real_countries(by_country))
    cdn_count = int((by_country.get("ZZ") or {}).get("count") or 0)
    site = urls.get("site") or ""
    all_b64 = urls.get("all_b64.txt") or ""
    all_plain = urls.get("all.txt") or ""

    lines: list[str] = [
        "# Sub-MWRI",
        "",
        '<p align="center">',
        f'  <img alt="total" src="{_badge("configs", total, "blue")}">',
        f'  <img alt="countries" src="{_badge("countries", country_count, "orange")}">',
        f'  <img alt="updated" src="{_badge("updated", date, "blueviolet")}">',
        "</p>",
        "",
        '<p align="center" dir="rtl">',
        "  کانفیگ‌های تمیز و بدون تکرار؛ دسته‌بندی‌شده بر اساس کشور،",
        f"  با نام و پرچم هر کشور. {_promise_paragraph(summary)}",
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
            "## 🗂 Classic subs",
            "",
            "`sub1` اروپا، `sub2` قاره آمریکا، `sub3` آسیا، `sub4` اروپای محدود و",
            "`sub5` بقیه. برای هر کشور سقف تعداد هست تا یک کشور کل ساب را پر نکند.",
            "هر کدام دو نسخه دارد: متنی (`subN.txt`) و Base64 (`subN_sub.txt`).",
            "",
            "| # | Region | Configs | Text | Base64 (client link) |",
            "| --- | --- | --- | --- | --- |",
        ]
    )

    classic_chunks = summary.get("chunks") or []
    for chunk in classic_chunks:
        name = chunk.get("name") or ""
        count = int(chunk.get("count") or 0)
        text_url = urls.get(chunk.get("text") or "") or ""
        base64_url = urls.get(chunk.get("base64") or "") or ""
        label = chunk.get("label") or ""
        lines.append(f"| `{name}` | {label} | `{count}` | [txt]({text_url}) | `{base64_url}` |")

    if classic_chunks:
        lines.extend(["", "```text"])
        lines.extend(urls.get(chunk.get("base64") or "") or "" for chunk in classic_chunks)
        lines.append("```")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 📊 Live numbers",
            "",
            f"- **Published configs:** `{total}`",
            f"- **Countries:** `{country_count}`",
            (f"- **Behind a CDN:** `{cdn_count}`" if cdn_count else None),
            f"- **Classic subs:** `{len(classic_chunks)}`",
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

    # one ranking for every bucket: biggest first, so CDN sits at the top like any
    # other big country and the tiny unknown bucket ends up last on its own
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

    notes = []
    if by_country.get("ZZ"):
        notes.append(
            f"> 🌐 **CDN** — `{cdn_count}` configs sit behind a CDN (Cloudflare, …). Their IP "
            "belongs to the CDN, so the real server's country cannot be known; they live in "
            "`country/ZZ.txt` and never inflate any country's count."
        )
    if by_country.get("XX"):
        notes.append(
            f"> 🏳️ **Unknown** — `{int((by_country.get('XX') or {}).get('count') or 0)}` configs "
            "whose host could not be geolocated."
        )
    if notes:
        lines.append("")
        lines.extend(notes)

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
            "1. **Extract** — every link from the sources below, deduped by server endpoint"
            " (`host|port` only — one config per IP:port), never by display name.",
            "2. **Geo** — each endpoint host is resolved to a country"
            " (ip-api.com with ASN, 30-day cache in `state/geo.json`). Configs behind a CDN"
            " (Cloudflare, Fastly, …) go to their own 🌐 `CDN` bucket: the IP belongs to the"
            " CDN, so the real country cannot be known.",
            "3. **Order** — grouped by country, then host and port. Deterministic: a client's"
            " list never shuffles between runs.",
            f"4. **Publish** — everything lands on the `{config.OUTPUT_BRANCH}` orphan branch,"
            " force-pushed as one commit, so this repository never grows.",
            f"5. **Fail loud** — fewer than `{config.MIN_TOTAL_CONFIGS}` configs means the run"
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
            "(CDN-fronted configs carry 🌐; the flag is omitted when the country is unknown)",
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

    return "\n".join(line for line in lines if line is not None)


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

    # 2. geo
    attach_countries(entries)

    # 3. order and name
    ordered = order_entries(entries)
    published = rename_all(ordered)

    if len(published) < config.MIN_TOTAL_CONFIGS:
        log("")
        log("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
        log("!! FAIL-LOUD: published set is too small — nothing was published.")
        log(f"!!   extracted : {extracted}")
        log(f"!!   publishable: {len(published)}")
        log(f"!!   required  : {config.MIN_TOTAL_CONFIGS} (MIN_TOTAL_CONFIGS)")
        log("!! Clients keep the previous subscription; fix the sources first.")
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

    # The Pages site reads its data from the same origin: a 4 KB copy here is
    # (written only on a real run — a dry run must leave the repo untouched).
    # instant, while raw.githubusercontent.com is often slow or blocked inside Iran.
    docs_meta = ROOT_DIR / "docs" / "meta.json"
    try:
        if docs_meta.parent.is_dir():
            docs_meta.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            log(f"[=] wrote {docs_meta.relative_to(ROOT_DIR)} for the site")
    except OSError as exc:
        log(f"[!] could not write docs/meta.json: {exc}")

    # 6. publish
    try:
        # count real countries, not the CDN/unknown buckets
        real_countries = len(_real_countries(summary.get("by_country") or {}))
        cdn_count = int((summary["by_country"].get("ZZ") or {}).get("count") or 0)
        commit = publish_files(
            files,
            f"subs: {len(published)} configs "
            f"({real_countries} countries"
            + (f", {cdn_count} CDN" if cdn_count else "")
            + ")",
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
    log(f"countries : {len(summary['by_country'])}")
    log(f"protocols : {len(summary['by_protocol'])}")
    log(f"elapsed   : {elapsed:.1f}s")
    log("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
