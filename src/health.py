#!/usr/bin/env python3
"""Iran-side TCP reachability probe (health workstream).

Why this module exists
----------------------
A GitHub runner lives in Azure (US/EU).  Its packets never traverse an Iranian
consumer ISP, so whatever it can ``connect()`` to is *not* what an Iranian user
experiences: the runner happily reaches hosts that are filtered inside Iran, and
cannot reach hosts that still work there.  Measuring from the runner therefore
publishes the wrong set of configs.

``check-host.net`` runs free, key-less probes from real Iranian nodes.  We use
them as our vantage points::

    GET https://check-host.net/check-tcp?host=1.1.1.1:443&node=ir1.node.check-host.net&...
        Accept: application/json            (without it, HTML comes back)
    -> {"request_id": "5f38af24kf0d", "permanent_link": "...", "nodes": {...}, "ok": 1}

    GET https://check-host.net/check-result/<request_id>
    -> {"ir1.node.check-host.net": [{"address": "1.1.1.1", "time": 0.014982}],
        "ir5.node.check-host.net": [{"address": "1.1.1.1", "time": 0.014517}],
        "ir7.node.check-host.net": [{"address": "1.1.1.1", "time": 0.092682}]}

``time`` is in SECONDS (float); we store integer milliseconds.  A node that
could not reach the target answers with ``{"error": "..."}`` instead of a list,
and a node that has not finished yet answers ``null``.  Both mean "this vantage
point saw nothing", never "raise".

Public API (see CONTRACT.md):

    probe(hostports, budget, state_path, *, offline=None) -> dict[str, dict]
    is_alive(entry) -> bool
    staleness(entry) -> float

Design rules honoured here
--------------------------
* one ``check-tcp`` request per host, at most ``budget`` hosts per run;
* 3 Iranian nodes per host, rotated round-robin so that over time every host is
  seen from several different cities;
* poll every 1 s for at most 10 s, median of the successful times;
* ``sleep`` 1.2 s between submissions, exponential backoff (5 s -> 10 s -> 20 s)
  on HTTP 429/5xx, and the whole run stops after 3 consecutive hard failures;
* a ~4 minute wall-clock cap so the Action can never hang;
* atomic, sorted, UTF-8-without-BOM state file (temp file + ``os.replace``);
* nothing in here raises: a broken probe degrades to "unknown".
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import requests

# --------------------------------------------------------------------------- #
# Tuning knobs
# --------------------------------------------------------------------------- #

STATE_VERSION = 2

#: The eight free check-host.net vantage points inside Iran.
#: ir1/ir5/ir7 = Tehran, ir2 = Isfahan, ir3/ir4 = Shiraz, ir6 = Qom, ir8 = Tehran.
IRAN_NODES: tuple[str, ...] = (
    "ir1.node.check-host.net",
    "ir2.node.check-host.net",
    "ir3.node.check-host.net",
    "ir4.node.check-host.net",
    "ir5.node.check-host.net",
    "ir6.node.check-host.net",
    "ir7.node.check-host.net",
    "ir8.node.check-host.net",
)

NODES_PER_HOST = 3          # three vantage points per host
SUBMIT_INTERVAL = 1.2       # seconds between `check-tcp` submissions (politeness)
POLL_INTERVAL = 2.5         # seconds between `check-result` polls (1 s gets 429s)
POLL_LIMIT = 10.0           # give up on a single host after this many seconds
BACKOFF = (5.0, 10.0, 20.0)  # 429 / 5xx backoff ladder
MAX_CONSECUTIVE_FAILURES = 3
#: a 429 on check-result is rate limiting, not a dead service: retry a few
#: times inside the poll loop instead of aborting the whole run
POLL_429_RETRIES = 6
WALL_BUDGET = 240.0         # hard cap for one probe() run (~4 minutes)
HTTP_TIMEOUT = 15.0

BASE = "https://check-host.net"
USER_AGENT = "MWRI-health/2.0 (github.com/khode-mwri/Sub-MWRI)"

#: Hosts that cannot be a remotely hosted proxy; probing them only wastes budget
#: (and would leak our own LAN layout into a public state file).
PRIVATE_PREFIXES = (
    "127.",       # loopback v4
    "10.",        # RFC1918
    "192.168.",   # RFC1918
    "169.254.",   # link-local
    "0.",         # "this network"
    "::1",        # loopback v6
    "fe80:",
    "fc", "fd",   # unique-local v6 (fc00::/7) -- checked separately below
)
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan")
PRIVATE_HOSTS = {"localhost", "ip6-localhost", "ip6-loopback"}

OFFLINE_ENV = "MWRI_OFFLINE"
_TRUTHY = {"1", "true", "yes", "on", "y", "t"}

# --------------------------------------------------------------------------- #
# Indirection seams (tests monkeypatch these; production uses the real thing)
# --------------------------------------------------------------------------- #

_sleep = time.sleep
_monotonic = time.monotonic
_now_ts = time.time


def _http_get(url: str) -> tuple[int, str]:
    """One HTTP GET.  Returns ``(status_code, body_text)``.

    This is *the* seam the tests stub out -- ``health._http_get``.  Network-level
    failures are allowed to raise (``requests.RequestException``); the caller
    turns them into a hard failure.
    """
    response = requests.get(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
            "Cache-Control": "no-cache",
        },
        timeout=HTTP_TIMEOUT,
    )
    return response.status_code, response.text


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _warn(message: str) -> None:
    try:
        print(f"[health] {message}", file=sys.stderr)
    except Exception:  # pragma: no cover - a closed stderr must not kill the run
        pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> float | None:
    """ISO-8601 string -> epoch seconds (UTC assumed when naive). None if unusable."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    try:
        return stamp.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _short_node(node: str) -> str:
    """"ir1.node.check-host.net" -> "ir1"."""
    return node.split(".", 1)[0]


def _label(nodes: Sequence[str]) -> str:
    """"ir1/ir5/ir7" -- the cluster label stored in the state file."""
    return "/".join(_short_node(node) for node in nodes)


def _nodes_for(cursor: int, count: int = NODES_PER_HOST) -> list[str]:
    """Round-robin window over IRAN_NODES, so successive hosts rotate vantage points."""
    total = len(IRAN_NODES)
    return [IRAN_NODES[(cursor + offset) % total] for offset in range(max(1, count))]


def _is_private(host: str) -> bool:
    probe = host.strip().strip("[]").lower()
    if not probe:
        return True
    if probe in PRIVATE_HOSTS:
        return True
    if probe.endswith(PRIVATE_SUFFIXES):
        return True
    if probe.startswith(PRIVATE_PREFIXES):
        # "fc"/"fd" are only unique-local when the remainder looks like an IPv6
        # literal, otherwise keep the host (a real hostname may start with "fc").
        if probe.startswith(("fc", "fd")) and ":" not in probe:
            return False
        return True
    return False


def _normalize_hostport(raw: Any) -> str | None:
    """"host:port" -> canonical "host:port"; None when invalid or private.

    Tolerates a full URL or a "user@host:port" tail because callers naturally
    reach for whatever the subscription line contained; the canonical form is
    what the state file is keyed by.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    if "://" in text:                       # vless://uuid@host:port?params#name
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if not text:
        return None

    if text.startswith("["):                # [2001:db8::1]:443
        end = text.find("]")
        if end < 0:
            return None
        host = text[1:end]
        rest = text[end + 1:]
        if not rest.startswith(":"):
            return None
        port_text = rest[1:]
        key_host = f"[{host}]"
    else:
        if text.count(":") != 1:
            return None
        host, port_text = text.rsplit(":", 1)
        key_host = host

    host = host.strip()
    if not host:
        return None
    if not port_text.isdigit():
        return None
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None
    if _is_private(host):
        return None
    return f"{key_host}:{port}"


def _age_key(hostport: str, entries: dict[str, dict]) -> tuple[int, float, str]:
    """Sort key for selection: never-measured first (0), then oldest, then name."""
    entry = entries.get(hostport)
    stamp = _parse_iso(entry.get("at")) if isinstance(entry, dict) else None
    if stamp is None:
        return (0, 0.0, hostport)
    return (1, stamp, hostport)


# --------------------------------------------------------------------------- #
# State file
# --------------------------------------------------------------------------- #


def _empty_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "updated_at": _now_iso(), "entries": {}}


def _load(state_path: Path) -> dict[str, dict]:
    """Read the merged table.  Missing/corrupt file -> {} (never raises)."""
    try:
        text = state_path.read_text(encoding="utf-8-sig")  # forgiving about old BOMs
    except FileNotFoundError:
        return {}
    except OSError as exc:
        _warn(f"cannot read {state_path}: {exc}")
        return {}
    except Exception as exc:  # pragma: no cover - defensive
        _warn(f"cannot read {state_path}: {exc}")
        return {}

    try:
        payload = json.loads(text)
    except Exception as exc:
        _warn(f"{state_path} is not valid JSON ({exc}); starting fresh")
        return {}

    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, dict):
        _warn(f"{state_path} has no usable 'entries' object; starting fresh")
        return {}

    table: dict[str, dict] = {}
    for key, value in entries.items():
        if isinstance(key, str) and isinstance(value, dict):
            table[key] = dict(value)
    return table


def _save(state_path: Path, entries: dict[str, dict]) -> None:
    """Atomic write: temp file in the same directory, then ``os.replace``.

    UTF-8 without BOM, LF, sorted keys, indent 2 -- so consecutive runs produce
    byte-identical files unless something actually changed (the workflow diffs
    them before publishing).
    """
    payload = {
        "version": STATE_VERSION,
        "updated_at": _now_iso(),
        "entries": entries,
    }
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"

    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    handle = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(state_path.parent), prefix=f".{state_path.name}.", suffix=".tmp"
        )
        handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        os.replace(tmp_name, state_path)
        tmp_name = None
    finally:
        if handle is not None:  # pragma: no cover - only on write errors
            try:
                handle.close()
            except Exception:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# HTTP conversation with check-host.net
# --------------------------------------------------------------------------- #


def _http_json(url: str) -> tuple[int, Any | None, str | None]:
    """GET + JSON decode.  Returns ``(status, payload, error)``; never raises."""
    try:
        status, body = _http_get(url)
    except Exception as exc:  # requests.* or anything a stub raises
        return 0, None, f"network: {type(exc).__name__}: {exc}"
    if status != 200:
        return status, None, f"HTTP {status}"
    try:
        return status, json.loads(body), None
    except Exception as exc:
        return status, None, f"bad JSON: {exc}"


def _is_throttled(status: int) -> bool:
    return status == 429 or 500 <= status <= 599


#: A failure is ``(kind, detail)``; kind is "rate" (throttled -> back off) or
#: "hard" (network error, unparsable reply, ...).  Both count towards the
#: 3-consecutive-failure stop, only "rate" triggers the 5/10/20 s backoff.
Failure = tuple[str, str]


def _remote_error(payload: Any) -> str | None:
    """check-host reports refusals *inside* a 200 body: ``{"error": "..."}``."""
    if isinstance(payload, dict):
        value = payload.get("error")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _is_rate_error(text: str) -> bool:
    lowered = text.lower()
    return "limit" in lowered or "too many" in lowered or "rate" in lowered or "slow" in lowered


def _submit(hostport: str, nodes: Sequence[str]) -> tuple[str | None, Failure | None]:
    """Queue one ``check-tcp`` probe.  Returns ``(request_id, failure)``."""
    from urllib.parse import urlencode

    query = urlencode([("host", hostport)] + [("node", node) for node in nodes])
    url = f"{BASE}/check-tcp?{query}"

    status, payload, error = _http_json(url)
    if _is_throttled(status):
        return None, ("rate", f"HTTP {status} from check-tcp")
    if error:
        return None, ("hard", error)

    # Verified live: over the limit, check-host answers
    #     200 {"error": "limit_exceeded"}
    # -- never a 429.  Misreading this as a plain failure would burn the budget.
    remote_error = _remote_error(payload)
    if remote_error is not None:
        kind = "rate" if _is_rate_error(remote_error) else "hard"
        return None, (kind, f"check-host refused: {remote_error!r}")

    request_id = payload.get("request_id") if isinstance(payload, dict) else None
    if not isinstance(request_id, str) or not request_id.strip():
        return None, ("hard", "no request_id in the check-tcp reply")
    return request_id.strip(), None


def _parse_result(payload: dict, nodes: Sequence[str]) -> tuple[list[float], list[str]]:
    """Extract successful ``time`` values (seconds) from a check-result body.

    Anything unexpected -- ``{"error": ...}``, ``null``, a string, a missing
    ``time`` -- silently means "this node saw nothing".
    """
    times: list[float] = []
    answered: list[str] = []
    for node in nodes:
        raw = payload.get(node)
        if not isinstance(raw, list):
            continue
        got: list[float] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            value = item.get("time")
            if value is None or isinstance(value, bool):
                continue
            try:
                seconds = float(value)
            except (TypeError, ValueError):
                continue
            if seconds < 0 or seconds != seconds:  # negative or NaN
                continue
            got.append(seconds)
        if got:
            times.extend(got)
            answered.append(node)
    return times, answered


def _complete(payload: dict, nodes: Sequence[str]) -> bool:
    """True once every requested node has produced a final answer (list or error)."""
    for node in nodes:
        if node not in payload:
            return False
        if payload[node] is None:  # still running
            return False
    return True


def _collect(
    request_id: str, nodes: Sequence[str]
) -> tuple[list[float], list[str], Failure | None]:
    """Poll ``check-result/<id>`` every second, up to ``POLL_LIMIT`` seconds."""
    url = f"{BASE}/check-result/{request_id}"
    deadline = _monotonic() + POLL_LIMIT
    # Bounded on two axes: wall time (the real guarantee) and attempt count (so a
    # pathological clock or a stubbed sleep can never turn this into a spin loop).
    max_attempts = int(POLL_LIMIT / POLL_INTERVAL) + 1
    attempts = 0
    times: list[float] = []
    answered: list[str] = []
    saw_payload = False
    throttles = 0
    last_error = "no usable check-result reply"

    while attempts < max_attempts:
        attempts += 1
        status, payload, error = _http_json(url)
        if _is_throttled(status):
            # Rate limited, not a dead service: back off and keep polling this host.
            # Returning here aborted the whole run with 0 measurements on the first
            # real CI attempt, which is far worse than waiting a few seconds.
            throttles += 1
            if throttles > POLL_429_RETRIES:
                return [], [], ("rate", f"HTTP {status} from check-result (after {throttles} retries)")
            _sleep(min(BACKOFF[min(throttles - 1, len(BACKOFF) - 1)], 8.0))
            attempts -= 1  # a throttle must not consume the poll budget
            continue

        exhausted = attempts >= max_attempts
        remote_error = _remote_error(payload)
        if remote_error is not None:
            # Same 200-with-error shape as check-tcp; the whole run should back off.
            kind = "rate" if _is_rate_error(remote_error) else "hard"
            return [], [], (kind, f"check-result refused: {remote_error!r}")
        if error or not isinstance(payload, dict):
            # One unusable answer is not fatal: keep whatever we already have and
            # keep asking, unless the budget for this host is spent.  If *every*
            # poll failed we must not call the target "dead" -- check-host never
            # answered, so the honest answer is "unknown" (a hard failure).
            last_error = error or "check-result was not a JSON object"
            if exhausted or _monotonic() >= deadline:
                if saw_payload:
                    return times, answered, None
                return [], [], ("hard", last_error)
            _sleep(POLL_INTERVAL)
            continue

        saw_payload = True
        times, answered = _parse_result(payload, nodes)
        if _complete(payload, nodes):
            return times, answered, None
        if exhausted or _monotonic() >= deadline:
            return times, answered, None  # partial: use the nodes that did answer
        _sleep(POLL_INTERVAL)

    if saw_payload:
        return times, answered, None
    return [], [], ("hard", last_error)


def _measure(
    hostport: str, nodes: Sequence[str]
) -> tuple[dict | None, Failure | None]:
    """Measure one host.  Returns ``(result, failure)``.

    ``result`` is ``{ok, ms, node}`` -- a *measurement*, even when ``ok`` is
    False because no Iranian node could reach the target.  ``failure`` is set
    only when we never got an answer from check-host itself ("rate"/"hard").
    """
    request_id, failure = _submit(hostport, nodes)
    if failure is not None:
        return None, failure

    times, answered, failure = _collect(request_id, nodes)
    if failure is not None:
        return None, failure

    ms: int | None = None
    if times:
        ms = int(round(statistics.median(times) * 1000))

    label = _label(answered) if answered else _label(nodes)
    return {"ok": ms is not None, "ms": ms, "node": label}, None


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def is_alive(entry: dict | None) -> bool:
    """True when the last measurement from inside Iran succeeded."""
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("ok"))


def staleness(entry: dict | None) -> float:
    """Seconds since the last measurement; ``inf`` when never measured."""
    if not isinstance(entry, dict):
        return float("inf")
    stamp = _parse_iso(entry.get("at"))
    if stamp is None:
        return float("inf")
    try:
        age = _now_ts() - stamp
    except Exception:  # pragma: no cover
        return float("inf")
    if age != age:  # NaN
        return float("inf")
    return max(0.0, age)


def _offline_requested(offline: bool | None) -> bool:
    if isinstance(offline, bool):
        return offline
    raw = os.environ.get(OFFLINE_ENV, "")
    return raw.strip().lower() in _TRUTHY


def probe(
    hostports: list[str],
    budget: int,
    state_path: Path,
    *,
    offline: bool | None = None,
) -> dict[str, dict]:
    """Probe up to ``budget`` hosts from Iranian vantage points.

    Merges the existing table at ``state_path``, measures the ``budget`` entries
    with the oldest ``at`` (never-measured first), persists the merged table,
    and returns it.  Never raises: on any internal error the loaded table is
    returned unchanged.  ``offline=True`` (or ``MWRI_OFFLINE=1``) is a strict
    no-op: no HTTP, no write, existing table returned.
    """
    state_path = Path(state_path)
    entries = _load(state_path)

    try:
        if _offline_requested(offline):
            _warn("offline mode: returning the existing table untouched")
            return {key: dict(value) for key, value in entries.items()}

        return _probe_online(hostports, budget, state_path, entries)
    except Exception as exc:  # pragma: no cover - belt and braces
        _warn(f"probe aborted: {type(exc).__name__}: {exc}")
        return entries


def _probe_online(
    hostports: Iterable[str],
    budget: int,
    state_path: Path,
    entries: dict[str, dict],
) -> dict[str, dict]:
    try:
        limit = max(0, int(budget))
    except Exception:
        _warn(f"invalid budget {budget!r}; probing nothing")
        return entries

    # --- selection: dedupe, validate, oldest first, deterministic tie-break ---
    candidates: list[str] = []
    seen: set[str] = set()
    skipped = 0
    for raw in hostports or []:
        hostport = _normalize_hostport(raw)
        if hostport is None:
            skipped += 1
            continue
        dedupe_key = hostport.lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        candidates.append(hostport)
    if skipped:
        _warn(f"skipped {skipped} invalid/private host:port value(s)")

    ordered = sorted(candidates, key=lambda hostport: _age_key(hostport, entries))
    selected = ordered[:limit]

    if not selected:
        _warn(f"nothing to probe ({len(candidates)} candidate(s), budget {limit})")
        _save(state_path, entries)
        return entries

    # --- measurement loop -------------------------------------------------- #
    started = _monotonic()
    consecutive = 0
    submitted = 0
    cursor = 0
    measured = 0
    stop_reason = "done"

    for hostport in selected:
        elapsed = _monotonic() - started
        if elapsed > WALL_BUDGET:
            stop_reason = f"wall-clock cap ({elapsed:.0f}s > {WALL_BUDGET:.0f}s)"
            _warn(f"stopping: {stop_reason}")
            break

        nodes = _nodes_for(cursor)
        cursor += 1

        if submitted:  # politeness: never fire submissions back to back
            _sleep(SUBMIT_INTERVAL)
        submitted += 1

        previous = entries.get(hostport)
        previous_failures = 0
        if isinstance(previous, dict):
            try:
                previous_failures = max(0, int(previous.get("failures", 0) or 0))
            except Exception:
                previous_failures = 0

        result, failure = _measure(hostport, nodes)

        if result is None:
            kind, detail = failure if failure is not None else ("hard", "unknown")
            consecutive += 1
            # NO measurement happened, so we do NOT touch the table: an entry here
            # must always be a real observation from Iran.  Writing ok=False would
            # both lose the last good measurement and, via the `failures` counter,
            # eventually make main.py drop a perfectly healthy host because
            # *check-host* was busy.  The host simply stays "unknown" this run and,
            # having no (or an old) `at`, is selected first again next run.
            _warn(f"{hostport}: {detail} (no measurement; entry left untouched)")
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                stop_reason = f"{consecutive} consecutive hard failures"
                _warn(f"stopping the run after {stop_reason}")
                break
            if kind == "rate":
                _sleep(BACKOFF[min(consecutive - 1, len(BACKOFF) - 1)])
            continue

        # check-host answered us -- whatever it saw is a *measurement*.  So the
        # consecutive-failure counter resets even when the target is unreachable.
        consecutive = 0
        measured += 1
        alive = bool(result["ok"])
        # A measurement that sees nothing from Iran is a failed measurement:
        # increment the streak so main.py can drop it at >= 3.
        failures = 0 if alive else previous_failures + 1
        entries[hostport] = {
            "ok": alive,
            "ms": result["ms"],
            "node": result["node"],
            "at": _now_iso(),
            "failures": failures,
        }
        if alive:
            _warn(f"{hostport}: {result['ms']}ms via {result['node']}")
        else:
            _warn(f"{hostport}: unreachable from {result['node']} -> failures={failures}")

    if stop_reason != "done":
        _warn(f"partial run: {measured}/{len(selected)} host(s) measured")
    else:
        _warn(f"probed {measured}/{len(selected)} host(s)")

    _save(state_path, entries)
    return entries


# --------------------------------------------------------------------------- #
# CLI: `python src/health.py --dry-run` etc.
# --------------------------------------------------------------------------- #


def _main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Iran-side reachability probe")
    parser.add_argument("hostports", nargs="*", help="host:port values to probe")
    parser.add_argument("--budget", type=int, default=40)
    parser.add_argument("--state", default="state/health.json")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="offline: read the state file and print it, touch nothing, no network",
    )
    args = parser.parse_args(argv)

    table = probe(
        args.hostports,
        args.budget,
        Path(args.state),
        offline=True if args.dry_run else None,
    )
    print(json.dumps({"version": STATE_VERSION, "entries": table}, ensure_ascii=False,
                     sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
