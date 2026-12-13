# CONTRACT — Sub-MWRI rebuild

This file is the interface spec for the three concurrent workstreams (core, health,
publishing). It is the source of truth: implement exactly these signatures. Do not
edit another workstream's files.

## Goal

Turn the repo from "a script that dumps configs" into a service:

1. **Filter for quality** — a config is published only if it is alive as seen **from
   inside Iran** (see `src/health.py`), because a GitHub runner in Azure cannot
   measure an Iranian user's reality.
2. **Never grow the repository** — generated subscriptions are published to an
   orphan branch that is force-pushed every run (one commit, no history), so the
   repo stays ~1 MB forever.
3. **Split by country and by protocol** — a country flag in the display name, plus a
   per-country and per-protocol subscription, all listed on a GitHub Pages site.
4. **Do not pressure GitHub** — conditional requests on sources, publish only when
   the content actually changed, one commit per run at most, no large blobs.

## Repository facts

* Owner/name must be derived at runtime: `os.environ["GITHUB_REPOSITORY"]`
  (`owner/repo`), defaulting to `khode-mwri/Sub-MWRI`. The old hard-coded
  `imTruck/MWRI` produced 404 links.
* Python 3.11+, one dependency allowed: `requests`. No asyncio-only libs.
* `main` holds **code only**. `subs` (orphan) holds generated artifacts. `docs/` on
  `main` is the GitHub Pages source.
* Actions: public repo ⇒ minutes are free, but keep the workflow short and
  idempotent (`cancel-in-progress`, `paths-ignore`, skip publishing when unchanged).

## Modules and exact signatures

### `src/config.py` (owner: core)

```python
SOURCES: list[str]
NAME_PREFIX: str          # "mwri"
EMOJI: str                # "🧘🏽"
CHUNK_SIZE: int           # 300
TIMEOUT: int              # 20
MIN_TOTAL_CONFIGS: int    # fail-loud threshold, default 50
HEALTH_BUDGET_PER_RUN: int  # max hosts probed per run, default 40
IRAN_NODES: list[str]     # check-host node ids, see health
OUTPUT_BRANCH: str        # "subs"
OWNER: str                # derived, see above
REPO: str
```

### `src/extract.py` (owner: core)

```python
def unwrap_markdown_url(value: str) -> str
def decode_base64_loose(value: str) -> str | None
def extract_links(text: str) -> list[str]
def endpoint_of(link: str) -> tuple[str, int, str] | None
    """(host, port, scheme) for dedupe/geo/health. None when unparsable."""
def canonical_key(link: str) -> str
    """Dedupe identity: scheme+host+port+uuid/password+network+sni, NOT the name."""
def rename_config(link: str, new_name: str) -> str | None
```

### `src/geo.py` (owner: core)

```python
def country_for(host: str) -> dict | None
    """{"code": "DE", "name": "Germany", "flag": "🇩🇪"} or None.
    Cached in state/geo.json (host -> country, 30-day TTL).
    Primary source: ip-api.com/batch (100 hosts/request, 45 req/min).
    Never raises; returns None on failure."""
```

### `src/health.py` (owner: health)

```python
def probe(hostports: list[str], budget: int, state_path: Path) -> dict[str, dict]
    """TCP-reachability from IRANIAN nodes via check-host.net.
    Returns {hostport: {"ok": bool, "ms": int|None, "node": str, "at": iso}}.
    Picks the `budget` oldest-unmeasured hosts, 3 Iranian nodes per host,
    median of the successful times, honours HTTP 429 with backoff,
    persists the merged table to state_path. Never raises."""
def is_alive(entry: dict | None) -> bool
    """True when the last measurement succeeded."""
def staleness(entry: dict | None) -> float
    """Seconds since the last measurement (inf when never measured)."""
```

Rules the implementer must respect: one HTTP request per host (`check-tcp`), poll
`check-result/<id>` up to ~10 s, `sleep` ≥ 1 s between submissions, and a hard cap of
`budget` requests per run. Iran node ids: `ir1`…`ir8` (Tehran, Isfahan, Shiraz, Qom).

### `src/formats.py` (owner: core)

```python
def to_clash_yaml(entries: list[dict]) -> str      # proxies: + proxy-groups
def to_singbox_json(entries: list[dict]) -> str    # outbounds
def to_plain(links: list[str]) -> str
def to_base64(text: str) -> str
```

### `src/publish.py` (owner: publishing)

```python
def publish(files: dict[str, str], branch: str = "subs", message: str = "") -> str
    """Write `files` ({relative_path: text}) to an ORPHAN branch and force-push it,
    so the branch always has exactly one commit and the repo never grows.
    Returns the commit sha. Raises on failure (the workflow must fail loudly)."""
def raw_url(path: str) -> str
def page_url(path: str) -> str
```

### `src/main.py` (owner: core)

Orchestrates: extract → dedupe (`canonical_key`) → geo → probe (health) → order →
formats → publish → README. Ordering rule:

1. alive before dead; 2. faster `ms` first; 3. stable tie-break by
`(country_code, host, port)` — **no randomness**, so a client's list does not shuffle
between runs.

Filters: a host that failed 3 consecutive measurements is dropped from the published
set (kept in state with a `failures` counter). If `len(published) < MIN_TOTAL_CONFIGS`
the run must **exit non-zero** and publish nothing, so users never get an empty sub.

## Generated artifacts (on the `subs` branch)

```
subs/all.txt  subs/all_b64.txt
subs/country/<CC>.txt            one per country, CC = 2-letter code
subs/protocol/<scheme>.txt       vless, vmess, trojan, ss, ssr, hysteria, hy2, tuic
subs/clash.yaml  subs/singbox.json
subs/meta.json    {"generated_at","total","alive","by_country":{...},"by_protocol":{...}}
```

## Docs site (owner: publishing)

`docs/index.html` + `docs/app.js` + `docs/style.css`, served by GitHub Pages from
`main`/`docs`, loading `subs/meta.json` from the raw branch. Must show: total/alive
counts, per-country cards with flag + copy button, per-protocol cards, the Clash/
sing-box links, and the last update time. RTL, dark, mobile-first, no framework.

## Hard rules for every workstream

* UTF-8 without BOM. LF line endings. `python -m py_compile` must pass.
* Never commit `state/` secrets; `state/*.json` is public metadata only.
* Never print or commit tokens.
* Do not run `git push`, do not create tags, do not touch `.github/` unless you own
  the publishing workstream.
* Add a `tests/` file for your own module and make it runnable with `python
  tests/test_<module>.py` (no pytest dependency; plain asserts + a main()).
