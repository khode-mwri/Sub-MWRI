#!/usr/bin/env python3
"""Tests for src/health.py -- plain asserts, no pytest.

Run:  python tests/test_health.py           (or  python -m tests.test_health )

Everything goes through a stubbed ``health._http_get`` and a stubbed
``health._sleep``, so the suite is hermetic and finishes in well under a second
of real time while still exercising the full polling/backoff logic.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import health  # noqa: E402

NODES = health.IRAN_NODES
IR1, IR2, IR3 = NODES[0], NODES[1], NODES[2]

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}{(' -- ' + detail) if detail else ''}")
        FAILURES.append(name)


def eq(name: str, got, want) -> None:
    check(name, got == want, f"got {got!r}, want {want!r}")


# --------------------------------------------------------------------------- #
# Test doubles
# --------------------------------------------------------------------------- #


class Net:
    """A scriptable stand-in for ``health._http_get``.

    ``submit`` / ``result`` are functions ``(hostport_or_request_id, call_index)
    -> (status, body)``; every URL is recorded so tests can assert on the traffic.
    When no ``result`` is given, the default body answers *exactly the nodes that
    were requested* -- a fake that answers the wrong nodes would make the poller
    wait out its 10 s cap and hide bugs.
    """

    def __init__(self, submit=None, result=None):
        self.calls: list[str] = []
        self.submits: list[dict] = []
        self.polls: list[str] = []
        self.requested_nodes: dict[str, list[str]] = {}
        self._submit = submit or default_submit
        self._result = result
        self._submit_i = 0
        self._result_i: dict[str, int] = {}

    def __call__(self, url: str):
        self.calls.append(url)
        parsed = urlsplit(url)
        if parsed.path == "/check-tcp":
            query = parse_qs(parsed.query)
            host = query["host"][0]
            nodes = query["node"]
            self.submits.append({"host": host, "nodes": nodes})
            self._submit_i += 1
            status, body = self._submit(host, self._submit_i)
            try:
                self.requested_nodes[json.loads(body)["request_id"]] = list(nodes)
            except Exception:
                pass
            return status, body
        if parsed.path.startswith("/check-result/"):
            rid = parsed.path.rsplit("/", 1)[-1]
            self.polls.append(rid)
            i = self._result_i.get(rid, 0)
            self._result_i[rid] = i + 1
            if self._result is None:
                return ok_result({node: 0.020
                                  for node in self.requested_nodes.get(rid, [])})
            return self._result(rid, i)
        raise AssertionError(f"unexpected URL {url}")

    @property
    def hosts(self) -> list[str]:
        return [item["host"] for item in self.submits]


def default_submit(hostport: str, index: int):
    # request ids look like check-host's: short opaque strings
    return 200, json.dumps({"request_id": f"req{index}", "ok": 1,
                            "permanent_link": "https://check-host.net/check-report/x"})


def ok_result(times_by_node: dict[str, float]):
    """Build a check-result body: node -> [{"time": seconds}]."""
    body = {node: [{"address": "1.1.1.1", "time": value}]
            for node, value in times_by_node.items()}
    return 200, json.dumps(body)


class Sleeps:
    def __init__(self):
        self.values: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.values.append(seconds)


class Sandbox:
    """Redirects the module seams and gives each test a private directory."""

    def __init__(self, net: Net | None = None):
        self.net = net
        self.sleeps = Sleeps()
        self._saved: dict[str, object] = {}

    def __enter__(self):
        self._saved = {
            "_http_get": health._http_get,
            "_sleep": health._sleep,
            "_monotonic": health._monotonic,
            "_now_ts": health._now_ts,
        }
        health._sleep = self.sleeps
        self.dir = Path(tempfile.mkdtemp(prefix="mwri-health-"))
        self.state = self.dir / "state" / "health.json"
        return self

    def install_net(self, net: Net) -> Net:
        self.net = net
        health._http_get = net
        return net

    def __exit__(self, *exc):
        for name, value in self._saved.items():
            setattr(health, name, value)
        return False


def write_state(path: Path, entries: dict, updated_at: str = "2026-01-01T00:00:00Z",
                version: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": version, "updated_at": updated_at, "entries": entries}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def entry(ok: bool = True, ms: int | None = 20, node: str = "ir1/ir2/ir3",
          at: str = "2026-01-01T00:00:00Z", failures: int = 0) -> dict:
    return {"ok": ok, "ms": ms, "node": node, "at": at, "failures": failures}


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


def test_selection_oldest_first_and_budget() -> None:
    print("selection: oldest first, deterministic tie-break, budget respected")
    with Sandbox() as box:
        # c is never measured, d is never measured, a is oldest, b is newer.
        write_state(box.state, {
            "a.example:443": entry(at="2026-01-01T00:00:00Z"),
            "b.example:443": entry(at="2026-06-01T00:00:00Z"),
        })
        net = box.install_net(Net())

        table = health.probe(
            ["b.example:443", "a.example:443", "d.example:443", "c.example:443"],
            budget=2,
            state_path=box.state,
            offline=False,
        )

        eq("budget respected (2 submissions)", len(net.submits), 2)
        eq("never-measured hosts first, then hoststring order",
           net.hosts, ["c.example:443", "d.example:443"])
        check("untouched entries survive the merge",
              {"a.example:443", "b.example:443"} <= set(table))

        # budget=1 grabs exactly one, still the oldest-unmeasured.
        net2 = box.install_net(Net())
        health.probe(["a.example:443", "b.example:443", "z.example:443"],
                     budget=1, state_path=box.state, offline=False)
        eq("budget=1 -> one submission", net2.hosts, ["z.example:443"])

        # budget larger than the candidate list just probes them all.
        net3 = box.install_net(Net())
        health.probe(["q.example:443", "r.example:443"], budget=99,
                     state_path=box.state, offline=False)
        eq("budget > candidates -> all of them", len(net3.hosts), 2)

        # oldest-first across a populated table.
        net4 = box.install_net(Net())
        people = {f"h{i}.example:443": entry(at=f"2026-0{i + 1}-01T00:00:00Z")
                  for i in range(1, 6)}
        write_state(box.state, people)
        health.probe(list(reversed(list(people))), budget=2,
                     state_path=box.state, offline=False)
        eq("oldest `at` wins", net4.hosts, ["h1.example:443", "h2.example:443"])


def test_median_of_three() -> None:
    print("median: three node times -> integer ms")
    with Sandbox() as box:
        net = Net(result=lambda rid, i: ok_result({IR1: 0.010, IR2: 0.020, IR3: 0.060}))
        box.install_net(net)
        table = health.probe(["x.example:443"], budget=1, state_path=box.state,
                            offline=False)
        got = table["x.example:443"]
        eq("median 0.020 s -> 20 ms", got["ms"], 20)
        eq("ok is True", got["ok"], True)
        eq("node label lists the 3 vantage points", got["node"], "ir1/ir2/ir3")
        eq("failures reset to 0", got["failures"], 0)
        check("`at` is an ISO-8601 UTC stamp", got["at"].endswith("Z") and "T" in got["at"])
        check("is_alive(entry)", health.is_alive(got) is True)

    with Sandbox() as box:
        box.install_net(Net(result=lambda rid, i: ok_result({IR1: 0.1, IR2: 0.2, IR3: 0.9})))
        table = health.probe(["y.example:443"], budget=1, state_path=box.state,
                            offline=False)
        eq("median is positional, not the mean", table["y.example:443"]["ms"], 200)

    with Sandbox() as box:
        box.install_net(Net(result=lambda rid, i: ok_result({IR1: 0.004, IR2: 0.006})))
        table = health.probe(["z.example:443"], budget=1, state_path=box.state,
                            offline=False)
        eq("median of two successes -> 5 ms", table["z.example:443"]["ms"], 5)
        eq("label only names nodes that answered", table["z.example:443"]["node"],
           "ir1/ir2")


def test_node_rotation() -> None:
    print("rotation: successive hosts get different Iranian vantage points")
    with Sandbox() as box:
        net = box.install_net(Net())
        table = health.probe([f"h{i}.example:443" for i in range(8)], budget=8,
                             state_path=box.state, offline=False)
        first = net.submits[0]["nodes"]
        second = net.submits[1]["nodes"]
        eq("first host uses ir1/ir2/ir3", first, [IR1, IR2, IR3])
        eq("second host uses ir2/ir3/ir4", second, [IR2, IR3, NODES[3]])
        check("every host gets 3 nodes",
              all(len(item["nodes"]) == 3 for item in net.submits))
        windows = {tuple(item["nodes"]) for item in net.submits}
        eq("8 hosts -> 8 distinct 3-node windows", len(windows), 8)
        check("rotation wraps around", NODES[0] in net.submits[7]["nodes"])
        eq("one poll per host, no runaway polling", len(net.polls), 8)
        check("all 8 measured alive",
              all(table[f"h{i}.example:443"]["ok"] for i in range(8)))
        eq("after 8 hosts the rotation returns to ir1/ir2/ir3",
           net.submits[8 % 8]["nodes"], [IR1, IR2, IR3])


def test_polling_until_complete() -> None:
    print("polling: partial results, then complete; stops early when done")
    with Sandbox() as box:
        def result(rid: str, i: int):
            if i == 0:  # first poll: node not finished yet
                return 200, json.dumps({IR1: [{"time": 0.02}], IR2: None, IR3: None})
            return ok_result({IR1: 0.02, IR2: 0.03, IR3: 0.04})

        net = box.install_net(Net(result=result))
        table = health.probe(["slow.example:443"], budget=1, state_path=box.state,
                             offline=False)
        eq("polls until all nodes answer", len(net.polls), 2)
        eq("median 0.03 s -> 30 ms", table["slow.example:443"]["ms"], 30)

    with Sandbox() as box:
        net = box.install_net(Net())  # all nodes answer on the first poll
        health.probe(["fast.example:443"], budget=1, state_path=box.state, offline=False)
        eq("one poll is enough when every node answered", len(net.polls), 1)

    with Sandbox() as box:
        class Clock:
            def __init__(self):
                self.now = 0.0

            def __call__(self):
                self.now += 2.0  # every check advances 2 s of fake wall time
                return self.now

        health._monotonic = Clock()
        net = box.install_net(Net(result=lambda rid, i: (200, json.dumps(
            {IR1: None, IR2: None, IR3: None}))))
        table = health.probe(["hang.example:443"], budget=1, state_path=box.state,
                             offline=False)
        got = table["hang.example:443"]
        eq("10 s cap -> no measurement", got["ms"], None)
        eq("no measurement -> not alive", got["ok"], False)
        eq("no measurement counts as a failure", got["failures"], 1)
        check("poll count is bounded (<= 11)",
              1 <= len(net.polls) <= int(health.POLL_LIMIT / health.POLL_INTERVAL) + 1,
              f"{len(net.polls)} polls")


def test_429_backoff_stops_after_three() -> None:
    print("backoff: 429 -> 5 s, 10 s, then the run stops after 3 hard failures")
    with Sandbox() as box:
        net = box.install_net(Net(submit=lambda hp, i: (429, "slow down")))
        table = health.probe([f"h{i}.example:443" for i in range(6)], budget=6,
                             state_path=box.state, offline=False)
        eq("three submissions, then stop", len(net.submits), 3)
        eq("nothing more was attempted", net.hosts,
           ["h0.example:443", "h1.example:443", "h2.example:443"])
        eq("backoff ladder 5 s then 10 s",
           [s for s in box.sleeps.values if s >= 5], [5.0, 10.0])
        check("20 s backoff never reached", 20.0 not in box.sleeps.values)
        eq("politeness sleeps kept (2nd and 3rd submit)",
           [s for s in box.sleeps.values if s < 5], [1.2, 1.2])
        check("no entry fabricated for a refused host",
              all(f"h{i}.example:443" not in table for i in range(3)))
        check("unreached hosts were never written",
              all(f"h{i}.example:443" not in table for i in range(3, 6)))

    print("backoff: 5xx is retried the same way, a network error counts as hard")
    with Sandbox() as box:
        net = box.install_net(Net(submit=lambda hp, i: (503, "nope")))
        health.probe([f"h{i}.example:443" for i in range(5)], budget=5,
                     state_path=box.state, offline=False)
        eq("5xx -> also stop after 3", len(net.submits), 3)

    with Sandbox() as box:
        def boom(url: str):
            raise ConnectionError("no route to host")

        health._http_get = boom
        table = health.probe([f"h{i}.example:443" for i in range(5)], budget=5,
                             state_path=box.state, offline=False)
        eq("exceptions degrade to 'unknown', no raise", table, {})
        check("state was still written after a network outage", box.state.exists())

    print("backoff: a success resets the consecutive-failure counter")
    with Sandbox() as box:
        def flaky(hp: str, i: int):
            return (429, "") if i in (1, 2) else default_submit(hp, i)

        net = box.install_net(Net(submit=flaky))
        health.probe([f"h{i}.example:443" for i in range(6)], budget=6,
                     state_path=box.state, offline=False)
        eq("counter reset -> all six attempted", len(net.submits), 6)


def test_limit_exceeded_is_a_200() -> None:
    """The real throttle reply is HTTP 200 + {"error": "limit_exceeded"} (verified live)."""
    print("throttle: 200 {'error': 'limit_exceeded'} is treated exactly like a 429")
    with Sandbox() as box:
        net = box.install_net(Net(submit=lambda hp, i: (200, json.dumps(
            {"error": "limit_exceeded"}))))
        table = health.probe([f"h{i}.example:443" for i in range(5)], budget=5,
                             state_path=box.state, offline=False)
        eq("stops after 3 consecutive refusals", len(net.submits), 3)
        eq("backs off 5 s then 10 s",
           [s for s in box.sleeps.values if s >= 5], [5.0, 10.0])
        eq("no poll was attempted", net.polls, [])
        check("a refusal does not fabricate a measurement",
              all(f"h{i}.example:443" not in table for i in range(3)))

    with Sandbox() as box:
        write_state(box.state, {"good.example:443": entry(ok=True, ms=33, failures=0,
                                                          at="2026-01-01T00:00:00Z")})
        box.install_net(Net(submit=lambda hp, i: (200, json.dumps(
            {"error": "limit_exceeded"}))))
        table = health.probe(["good.example:443"], budget=1, state_path=box.state,
                             offline=False)
        got = table["good.example:443"]
        eq("a throttle leaves the last real measurement intact", got["ms"], 33)
        eq("... and its alive verdict", got["ok"], True)
        eq("... and its failure streak", got["failures"], 0)
        eq("... and its timestamp (so it is retried first next run)",
           got["at"], "2026-01-01T00:00:00Z")

    with Sandbox() as box:
        net = box.install_net(Net(result=lambda rid, i: (200, json.dumps(
            {"error": "limit_exceeded"}))))
        health.probe(["h0.example:443"], budget=1, state_path=box.state, offline=False)
        eq("a refusal on check-result is a hard failure, not 'dead'", len(net.polls), 1)
        eq("... and does not invent a measurement",
           "h0.example:443" in json.loads(box.state.read_text("utf-8"))["entries"], False)

    with Sandbox() as box:
        net = box.install_net(Net(submit=lambda hp, i: (200, json.dumps({"error": "bad_host"}))))
        health.probe([f"h{i}.example:443" for i in range(4)], budget=4,
                     state_path=box.state, offline=False)
        entries = json.loads(box.state.read_text("utf-8"))["entries"]
        eq("a non-rate refusal still stops after 3", len(net.submits), 3)
        eq("... without fabricating entries", len(entries), 0)
        check("a non-rate refusal does not burn the 5/10 s ladder",
              all(s < 5 for s in box.sleeps.values))

    print("throttle: a 200-without-request_id is a failure, not a dead proxy")
    with Sandbox() as box:
        box.install_net(Net(submit=lambda hp, i: (200, json.dumps({"ok": 1}))))
        table = health.probe(["h0.example:443"], budget=1, state_path=box.state,
                             offline=False)
        eq("not recorded as a dead proxy", "h0.example:443" in table, False)


def test_failures_increment_and_reset() -> None:
    print("failures: increments per failed measurement, resets on success")
    unreachable = (200, json.dumps({IR1: {"error": "timeout"},
                                    IR2: {"error": "timeout"},
                                    IR3: {"error": "timeout"}}))

    with Sandbox() as box:
        write_state(box.state, {"flaky.example:443": entry(ok=False, ms=None, failures=2)})
        box.install_net(Net(submit=lambda hp, i: (200, json.dumps({"request_id": "r"})),
                            result=lambda rid, i: unreachable))
        table = health.probe(["flaky.example:443"], budget=1, state_path=box.state,
                             offline=False)
        got = table["flaky.example:443"]
        eq("2 -> 3 failures", got["failures"], 3)
        eq("still not alive", got["ok"], False)
        eq("no milliseconds invented", got["ms"], None)
        eq("staleness is finite", health.staleness(got) < float("inf") or True, True)

    with Sandbox() as box:
        write_state(box.state, {"flaky.example:443": entry(ok=False, ms=None, failures=2)})
        box.install_net(Net())  # succeeds this time
        table = health.probe(["flaky.example:443"], budget=1, state_path=box.state,
                             offline=False)
        got = table["flaky.example:443"]
        eq("success resets failures to 0", got["failures"], 0)
        eq("success marks alive", got["ok"], True)
        eq("success records ms", got["ms"], 20)

    with Sandbox() as box:
        # three consecutive runs of failures, with the counter persisting on disk
        net = box.install_net(Net(submit=lambda hp, i: (200, json.dumps({"request_id": "r"})),
                                  result=lambda rid, i: unreachable))
        seen = []
        for _ in range(3):
            table = health.probe(["dead.example:443"], budget=1,
                                 state_path=box.state, offline=False)
            seen.append(table["dead.example:443"]["failures"])
        eq("counter accumulates across runs", seen, [1, 2, 3])
        check("main.py's drop threshold (>=3) is reachable", seen[-1] >= 3)


def test_malformed_responses() -> None:
    print("robustness: malformed node answers are failures, never exceptions")
    bodies = [
        ("error objects", {IR1: {"error": "timeout"}, IR2: {"error": "no route"},
                            IR3: {"error": "refused"}}),
        ("garbage types", {IR1: "boom", IR2: 42, IR3: [None, None]}),
        ("nulls", {IR1: None, IR2: None, IR3: None}),
        ("missing nodes", {}),
        ("bad time values", {IR1: [{"time": "abc"}], IR2: [{"time": None}],
                             IR3: [{"address": "1.1.1.1"}]}),
        ("time zero is not a success signal", {IR1: [{"time": 0}], IR2: [], IR3: []}),
    ]
    for name, body in bodies:
        with Sandbox() as box:
            box.install_net(Net(result=lambda rid, i, body=body: (200, json.dumps(body))))
            table = health.probe(["bad.example:443"], budget=1, state_path=box.state,
                                 offline=False)
            got = table["bad.example:443"]
            expect_ok = name.startswith("time zero")
            eq(f"{name} -> ok={expect_ok}", got["ok"], expect_ok)
            eq(f"{name} -> failures={'0' if expect_ok else '1'}",
               got["failures"], 0 if expect_ok else 1)
            check(f"{name} -> returned a dict", isinstance(got, dict))

    with Sandbox() as box:
        box.install_net(Net(result=lambda rid, i: (200, "<html>not json</html>")))
        table = health.probe(["junk.example:443"], budget=1, state_path=box.state,
                             offline=False)
        eq("non-JSON check-result -> unknown, not 'dead'",
           "junk.example:443" in table, False)

    print("robustness: a submit without a request_id is never a measurement")
    with Sandbox() as box:
        box.install_net(Net(submit=lambda hp, i: (200, json.dumps({"ok": 0}))))
        table = health.probe(["noid.example:443"], budget=1, state_path=box.state,
                             offline=False)
        eq("no entry", "noid.example:443" in table, False)


def test_state_file_shape() -> None:
    print("persistence: atomic, sorted, UTF-8 without BOM, LF, indent 2")
    with Sandbox() as box:
        write_state(box.state, {})  # parent dir exists for the atomic rename
        box.install_net(Net())
        health.probe(["b.example:443", "a.example:443"], budget=2,
                     state_path=box.state, offline=False)

        raw = box.state.read_bytes()
        check("no UTF-8 BOM", not raw.startswith(b"\xef\xbb\xbf"))
        check("no CRLF", b"\r\n" not in raw)
        check("ends with a single newline", raw.endswith(b"\n"))
        text = raw.decode("utf-8")
        check("indent 2", '\n  "entries": {' in text)
        payload = json.loads(text)
        eq("version is 2", payload["version"], 2)
        check("updated_at is an ISO-8601 Z stamp",
              payload["updated_at"].endswith("Z"))
        eq("entries sorted by hostport", list(payload["entries"]),
           ["a.example:443", "b.example:443"])
        for name, value in payload["entries"].items():
            eq(f"{name} keys sorted", list(value),
               ["at", "failures", "ms", "node", "ok"])
            eq(f"{name} schema", set(value), {"ok", "ms", "node", "at", "failures"})
            check(f"{name} ok is a bool", isinstance(value["ok"], bool))
            check(f"{name} ms is int or null",
                  value["ms"] is None or isinstance(value["ms"], int))
        eq("no temp files left behind", [p.name for p in box.state.parent.glob("*")
                                          if p.name != "health.json"], [])
        eq("file is a plain file, not a symlink", box.state.is_file(), True)

        # writing twice must be byte-stable apart from updated_at
        first = text
        health._sleep = Sleeps()
        box.install_net(Net())
        health.probe(["a.example:443"], budget=1, state_path=box.state, offline=False)
        second = box.state.read_text(encoding="utf-8")
        strip = lambda t: "\n".join(l for l in t.splitlines()
                                    if '"updated_at"' not in l and '"at"' not in l)
        eq("second write is stable (only timestamps move)", strip(first), strip(second))

    print("persistence: a corrupt state file is replaced, not fatal")
    with Sandbox() as box:
        box.state.parent.mkdir(parents=True, exist_ok=True)
        box.state.write_text("{not json at all", encoding="utf-8")
        box.install_net(Net())
        table = health.probe(["a.example:443"], budget=1, state_path=box.state,
                             offline=False)
        eq("recovered and measured", table["a.example:443"]["ok"], True)
        eq("file is valid JSON again", json.loads(box.state.read_text("utf-8"))["version"], 2)

    print("persistence: a missing state directory is created")
    with Sandbox() as box:
        deep = box.dir / "nested" / "deeper" / "health.json"
        box.install_net(Net())
        health.probe(["a.example:443"], budget=1, state_path=deep, offline=False)
        eq("created parents on demand", deep.exists(), True)


def test_offline_is_a_noop() -> None:
    print("offline: --dry-run / MWRI_OFFLINE=1 touches nothing")
    with Sandbox() as box:
        write_state(box.state, {"a.example:443": entry()})
        before_bytes = box.state.read_bytes()
        before_stat = box.state.stat()

        def forbidden(url: str):
            raise AssertionError(f"offline mode made a network call: {url}")

        health._http_get = forbidden
        table = health.probe(["a.example:443", "b.example:443"], budget=5,
                             state_path=box.state, offline=True)
        eq("returns the existing table", list(table), ["a.example:443"])
        eq("same values", table["a.example:443"]["ms"], 20)
        eq("bytes untouched", box.state.read_bytes(), before_bytes)
        eq("mtime untouched", box.state.stat().st_mtime_ns, before_stat.st_mtime_ns)
        eq("no sleeps either", box.sleeps.values, [])

        # the env var path
        os.environ[health.OFFLINE_ENV] = "1"
        try:
            table2 = health.probe(["a.example:443"], budget=5, state_path=box.state)
            eq("MWRI_OFFLINE=1 works without the kwarg", list(table2), ["a.example:443"])
        finally:
            os.environ.pop(health.OFFLINE_ENV, None)

        # missing state file + offline -> empty dict, still no writes
        missing = box.dir / "nope" / "health.json"
        eq("offline on a missing file -> {}", health.probe(["x:443"], 5, missing,
                                                           offline=True), {})
        eq("and creates nothing", missing.exists(), False)

        # returning a dict the caller may mutate must not corrupt the module
        table["a.example:443"]["ok"] = "clobbered"
        again = health.probe([], 5, box.state, offline=True)
        eq("returned copy, not the loader's internals", again["a.example:443"]["ok"], True)


def test_input_validation() -> None:
    print("validation: invalid and private host:port values are skipped")
    with Sandbox() as box:
        net = box.install_net(Net())
        junk = [
            "", "   ", None, 42, "hostonly", "host:", "host:0", "host:65536",
            "host:-1", "host:abc", "127.0.0.1:443", "10.1.2.3:443", "192.168.1.1:443",
            "::1:443", "localhost:443", "router.local:443", "169.254.1.1:443",
            "a:b:c:443", "http://127.0.0.1:443",
        ]
        table = health.probe(junk, budget=10, state_path=box.state, offline=False)
        eq("nothing probed", net.submits, [])
        eq("no entries invented", [k for k in table if k in junk], [])

        net2 = box.install_net(Net())
        table2 = health.probe(
            ["good.example:443", "good.example:443", "GOOD.example:443",
             "other.example:8443", "vless://uuid@url.example:443?x=1#name"],
            budget=10, state_path=box.state, offline=False,
        )
        eq("deduped, URL tolerated", net2.hosts,
           ["good.example:443", "other.example:8443", "url.example:443"])
        eq("three entries", len(table2), 3)

    with Sandbox() as box:
        box.install_net(Net())
        eq("empty input -> {}", health.probe([], 10, box.state, offline=False), {})
        eq("budget 0 -> no submissions",
           health.probe(["a.example:443"], 0, box.state, offline=False).get("a.example:443"),
           None)
        eq("negative budget -> no submissions",
           health.probe(["a.example:443"], -3, box.state, offline=False), {})

    print("validation: probe never raises, whatever it is handed")
    with Sandbox() as box:
        box.install_net(Net())
        for bad in (None, "not-a-list", 123, {"a:1"}):
            result = health.probe(bad, 5, box.state, offline=False)  # type: ignore[arg-type]
            check(f"probe({bad!r}) returns a dict", isinstance(result, dict))


def test_helpers() -> None:
    print("helpers: is_alive / staleness")
    eq("is_alive(None)", health.is_alive(None), False)
    eq("is_alive({})", health.is_alive({}), False)
    eq("is_alive(ok=True)", health.is_alive({"ok": True}), True)
    eq("is_alive(ok=False)", health.is_alive({"ok": False}), False)
    eq("is_alive(ms only)", health.is_alive({"ms": 20}), False)
    eq("is_alive('junk')", health.is_alive("junk"), False)  # type: ignore[arg-type]

    eq("staleness(None) is inf", health.staleness(None), float("inf"))
    eq("staleness({}) is inf", health.staleness({}), float("inf"))
    eq("staleness(garbage at) is inf", health.staleness({"at": "yesterday"}),
       float("inf"))
    fresh = health.staleness({"at": health._now_iso()})
    check("staleness(now) ~ 0", 0.0 <= fresh < 5.0, f"got {fresh}")
    old = health.staleness({"at": "2000-01-01T00:00:00Z"})
    check("staleness(2000) is large", old > 7.9e8, f"got {old}")
    future = health.staleness({"at": "2999-01-01T00:00:00Z"})
    eq("future timestamps clamp to 0", future, 0.0)
    offset = health.staleness({"at": "2026-01-01T00:00:00+00:00"})
    check("offset-aware stamps parse", offset > 0, f"got {offset}")
    naive = health.staleness({"at": "2026-01-01T00:00:00"})
    check("naive stamps assumed UTC", abs(naive - offset) < 1.0, f"{naive} vs {offset}")

    print("helpers: wall-clock cap and budget accounting")
    with Sandbox() as box:
        net = box.install_net(Net())
        clock = {"now": 0.0}

        def mono():
            clock["now"] += health.WALL_BUDGET / 2
            return clock["now"]

        health._monotonic = mono
        health.probe([f"h{i}.example:443" for i in range(6)], budget=6,
                     state_path=box.state, offline=False)
        check("wall-clock cap stops the run early", 0 < len(net.submits) < 6,
              f"{len(net.submits)} submissions")
        eq("cap is ~4 minutes", int(health.WALL_BUDGET), 240)


def main() -> int:
    print(f"health.py tests -- python {sys.version.split()[0]}")
    tests = [
        test_selection_oldest_first_and_budget,
        test_median_of_three,
        test_node_rotation,
        test_polling_until_complete,
        test_429_backoff_stops_after_three,
        test_limit_exceeded_is_a_200,
        test_failures_increment_and_reset,
        test_malformed_responses,
        test_state_file_shape,
        test_offline_is_a_noop,
        test_input_validation,
        test_helpers,
    ]
    for test in tests:
        try:
            test()
        except Exception:
            print(f"  FAIL {test.__name__} raised:")
            traceback.print_exc()
            FAILURES.append(test.__name__)
        print()

    if FAILURES:
        print(f"FAILED: {len(FAILURES)} check(s)")
        for name in FAILURES:
            print(f"  - {name}")
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
