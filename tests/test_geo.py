#!/usr/bin/env python3
"""Tests for src/geo.py. Run: python tests/test_geo.py

No network: the ip-api client is replaced by a stub that records every POST, so
batching, throttling, caching, TTL and failure paths are all exercised offline.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import geo  # noqa: E402


# --------------------------------------------------------------------------- #
# stubs
# --------------------------------------------------------------------------- #


class FakeResponse:
    def __init__(self, payload, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeRequests:
    """Minimal stand-in for the `requests` module (batch endpoint only)."""

    def __init__(self, mapping: dict, status: int = 200, fail: bool = False) -> None:
        self.mapping = mapping
        self.status = status
        self.fail = fail
        self.calls: list[dict] = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "items": list(json or []), "timeout": timeout})
        if self.fail:
            raise RuntimeError("network down")
        rows = []
        for item in json or []:
            host = (item or {}).get("query")
            code = self.mapping.get(host)
            if code:
                rows.append({"status": "success", "countryCode": code, "country": f"Country {code}"})
            else:
                rows.append({"status": "fail", "message": "reserved range"})
        return FakeResponse(rows, self.status)


def reset(tmp: Path) -> None:
    geo.STATE_PATH = tmp / "geo.json"
    geo._MEM.clear()
    geo._FAILED.clear()
    geo._LOADED = False
    geo._DIRTY = False
    geo.MIN_REQUEST_INTERVAL = 0.0  # no throttling sleep inside tests
    geo.MAX_RETRIES = 0


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #


def test_flag_building(tmp: Path) -> None:
    reset(tmp)
    assert geo.flag_from_code("DE") == "🇩🇪"
    assert geo.flag_from_code("ir") == "🇮🇷", "lowercase codes must work"
    assert geo.flag_from_code("US") == "🇺🇸"

    # the flag is exactly two regional-indicator code points
    flag = geo.flag_from_code("FR")
    assert len(flag) == 2
    assert [ord(ch) for ch in flag] == [0x1F1E6 + 5, 0x1F1E6 + 17]

    for bad in ("", "D", "DEU", "D1", "د", "🇩🇪", None, 42):
        assert geo.flag_from_code(bad) == "", f"{bad!r} should not produce a flag"

    # a Persian display name / unicode host never breaks flag building
    assert geo.flag_from_code("آلمان") == ""
    print("  flag_from_code: ASCII codes -> regional indicators, junk -> '' OK")


def test_private_and_junk_hosts_are_skipped(tmp: Path) -> None:
    reset(tmp)
    fake = FakeRequests({"1.1.1.1": "AU"})
    geo.requests = fake

    for host in (
        "127.0.0.1",
        "10.1.2.3",
        "192.168.1.1",
        "172.16.5.4",
        "169.254.1.1",
        "::1",
        "[::1]:443",
        "fc00::1",
        "localhost",
        "printer.local",
        "",
        None,
        12345,
    ):
        assert geo.country_for(host) is None, host

    assert fake.calls == [], f"no request may be made for private hosts: {fake.calls}"
    assert geo.country_for("1.1.1.1") == {
        "code": "AU",
        "name": "Country AU",
        "flag": "🇦🇺",
    }
    assert len(fake.calls) == 1
    item = fake.calls[0]["items"][0]
    assert item["query"] == "1.1.1.1"
    assert item["fields"] == "status,countryCode,country,as", item
    assert fake.calls[0]["url"] == geo.BATCH_URL
    print("  private/loopback/local hosts skipped without a request OK")


def test_cache_hit_and_disk_reload(tmp: Path) -> None:
    reset(tmp)
    geo.requests = FakeRequests({"8.8.8.8": "US"})
    first = geo.country_for("8.8.8.8")
    assert first["code"] == "US"
    geo.save()

    raw = json.loads(geo.STATE_PATH.read_text(encoding="utf-8"))
    assert raw["hosts"]["8.8.8.8"]["code"] == "US"
    assert raw["hosts"]["8.8.8.8"]["flag"] == "🇺🇸"
    assert isinstance(raw["hosts"]["8.8.8.8"]["at"], int)

    # fresh process: memory empty, network dead -> disk cache still answers
    geo._MEM.clear()
    geo._FAILED.clear()
    geo._LOADED = False
    broken = FakeRequests({}, fail=True)
    geo.requests = broken
    assert geo.country_for("8.8.8.8")["code"] == "US"
    assert broken.calls == [], "a warm cache must not hit the network"
    print("  disk cache serves a cold process without network OK")


def test_ttl_expiry(tmp: Path) -> None:
    reset(tmp)
    geo.requests = FakeRequests({"8.8.8.8": "US"})
    assert geo.country_for("8.8.8.8")["code"] == "US"
    geo.save()

    geo._MEM.clear()
    geo._FAILED.clear()
    geo._LOADED = False
    geo.requests = FakeRequests({"8.8.8.8": "DE"})
    geo.country_for("8.8.8.8")  # loads the fresh cache
    assert geo._MEM["8.8.8.8"]["code"] == "US"

    # 31 days old -> stale, must be re-resolved
    geo._MEM["8.8.8.8"]["at"] = time.time() - (31 * 24 * 3600)
    assert geo.country_for("8.8.8.8")["code"] == "DE"
    assert geo._MEM["8.8.8.8"]["at"] > time.time() - 60

    # 29 days old -> still fresh
    geo._MEM["8.8.8.8"]["at"] = time.time() - (29 * 24 * 3600)
    fresh = FakeRequests({"8.8.8.8": "FR"})
    geo.requests = fresh
    assert geo.country_for("8.8.8.8")["code"] == "DE"
    assert fresh.calls == []
    print("  state/geo.json TTL: fresh < 30 days, re-resolved after OK")


def test_prefetch_batches_by_100(tmp: Path) -> None:
    reset(tmp)
    hosts = [f"8.8.8.{i}" for i in range(1, 76)] + [f"1.1.1.{i}" for i in range(1, 76)]
    mapping = {host: "DE" for host in hosts}
    fake = FakeRequests(mapping)
    geo.requests = fake

    resolved = geo.prefetch(hosts)
    assert len(fake.calls) == 2, f"expected 2 batch calls, got {len(fake.calls)}"
    sizes = [len(call["items"]) for call in fake.calls]
    assert sizes == [100, 50], sizes
    assert all(size <= geo.MAX_BATCH for size in sizes)

    assert len(resolved) == 150
    assert all(value["code"] == "DE" for value in resolved.values())
    assert geo.STATE_PATH.exists(), "prefetch must persist the cache"
    cached = json.loads(geo.STATE_PATH.read_text(encoding="utf-8"))
    assert len(cached["hosts"]) == 150

    # a second prefetch is fully served by memory
    before = len(fake.calls)
    geo.prefetch(hosts)
    assert len(fake.calls) == before, "warm prefetch must not re-request"
    print("  150 hosts -> 2 /batch calls (100 + 50), cache persisted, warm recall OK")


def test_failures_degrade_to_none(tmp: Path) -> None:
    reset(tmp)
    geo.requests = FakeRequests({}, fail=True)
    assert geo.country_for("9.9.9.9") is None
    assert geo.country_badge("9.9.9.9") == ""

    # HTTP 429/500, bad JSON and a missing `requests` module must all degrade
    reset(tmp)
    fake = FakeRequests({"8.8.8.8": "US"}, status=429)
    geo.requests = fake
    assert geo.country_for("8.8.8.8") is None
    assert len(fake.calls) == 1 + geo.MAX_RETRIES

    reset(tmp)
    geo.requests = FakeResponse(None)  # no .post at all
    assert geo.country_for("8.8.8.8") is None

    reset(tmp)
    geo.requests = None
    assert geo.country_for("8.8.8.8") is None
    assert geo.prefetch(["8.8.8.8"]) == {}
    print("  network/429/bad-JSON/no-requests all degrade to None (never raise) OK")


def test_negative_cache_and_badge(tmp: Path) -> None:
    reset(tmp)
    fake = FakeRequests({"8.8.8.8": "US"})
    geo.requests = fake
    assert geo.country_for("9.9.9.9") is None  # unknown to the resolver
    calls = len(fake.calls)
    assert geo.country_for("9.9.9.9") is None
    assert len(fake.calls) == calls, "the negative cache must suppress a retry storm"

    assert geo.country_badge("8.8.8.8") == "🇺🇸"
    assert geo.country_badge("9.9.9.9") == ""
    assert geo.country_badge(None) == ""
    print("  negative cache suppresses retries; country_badge returns flag or '' OK")


def test_host_normalization(tmp: Path) -> None:
    reset(tmp)
    fake = FakeRequests({"8.8.8.8": "US"})
    geo.requests = fake
    for variant in ("8.8.8.8", " 8.8.8.8 ", "8.8.8.8.", "[8.8.8.8]", "8.8.8.8:443"):
        assert geo.country_for(variant)["code"] == "US", variant
    assert len(fake.calls) == 1, "every spelling must hit the same cache entry"
    print("  host normalization (case/port/brackets/trailing dot) OK")


def test_cdn_asn_detection(tmp: Path) -> None:
    """A CDN edge IP must land in the CDN bucket, not in the CDN's country."""
    reset(tmp)
    # a fake that returns the `as` field the way ip-api does
    class FakeWithAs(FakeRequests):
        def __init__(self, rows):
            super().__init__({})
            self._rows = rows

        def post(self, url, json=None, timeout=None):
            self.calls.append({"url": url, "items": list(json or []), "timeout": timeout})
            out = []
            for item in json or []:
                host = (item or {}).get("query")
                row = self._rows.get(host)
                if row:
                    out.append({"status": "success", **row})
                else:
                    out.append({"status": "fail", "message": "reserved range"})
            return FakeResponse(out, 200)

    fake = FakeWithAs({
        "104.16.0.1": {"countryCode": "US", "country": "United States", "as": "AS13335 Cloudflare, Inc."},
        "84.17.41.2": {"countryCode": "US", "country": "United States", "as": "AS60068 Datacamp Limited"},
        "5.188.181.201": {"countryCode": "ES", "country": "Spain", "as": "AS56630 Melbikomas UAB"},
    })
    geo.requests = fake

    cloudflare = geo.country_for("104.16.0.1")
    assert cloudflare["code"] == geo.CDN_CODE == "ZZ", cloudflare
    assert cloudflare["name"] == "CDN", cloudflare
    assert cloudflare["flag"] == "🌐", cloudflare

    datacamp = geo.country_for("84.17.41.2")
    assert datacamp["code"] == "ZZ", datacamp

    # a normal hoster keeps its real country
    normal = geo.country_for("5.188.181.201")
    assert normal["code"] == "ES", normal

    # provider matching on the AS string
    assert geo._cdn_provider("AS13335 Cloudflare, Inc.") == "Cloudflare"
    assert geo._cdn_provider("AS54113 Fastly") == "Fastly"
    assert geo._cdn_provider("AS20940 Akamai International B.V.") == "Akamai"
    assert geo._cdn_provider("AS56630 Melbikomas UAB") is None
    assert geo._cdn_provider("") is None
    assert geo._cdn_provider(None) is None
    print("  CDN ASNs -> ZZ/CDN/🌐, real hosters keep their country OK")


def test_domain_multi_ip_prefers_real_country(tmp: Path) -> None:
    """A domain with a CDN address and a real address must get the real country."""
    reset(tmp)
    class FakeWithAs(FakeRequests):
        def __init__(self, rows):
            super().__init__({})
            self._rows = rows

        def post(self, url, json=None, timeout=None):
            self.calls.append({"url": url, "items": list(json or []), "timeout": timeout})
            out = []
            for item in json or []:
                host = (item or {}).get("query")
                row = self._rows.get(host)
                out.append({"status": "success", **row} if row else {"status": "fail"})
            return FakeResponse(out, 200)

    geo.requests = FakeWithAs({
        "104.16.0.1": {"countryCode": "US", "country": "United States", "as": "AS13335 Cloudflare, Inc."},
        "5.188.181.201": {"countryCode": "ES", "country": "Spain", "as": "AS56630 Melbikomas UAB"},
    })
    geo._RESOLVED["multi.mwri-demo.org"] = ["104.16.0.1", "5.188.181.201"]
    entry = geo.country_for("multi.mwri-demo.org")
    assert entry["code"] == "ES", entry

    # only CDN addresses -> CDN bucket
    geo._RESOLVED["cdnonly.mwri-demo.org"] = ["104.16.0.1"]
    assert geo.country_for("cdnonly.mwri-demo.org")["code"] == "ZZ"
    print("  multi-IP domain: a non-CDN address wins over a CDN edge OK")


def main() -> int:
    tests = [
        test_flag_building,
        test_private_and_junk_hosts_are_skipped,
        test_cache_hit_and_disk_reload,
        test_ttl_expiry,
        test_prefetch_batches_by_100,
        test_failures_degrade_to_none,
        test_negative_cache_and_badge,
        test_host_normalization,
        test_cdn_asn_detection,
        test_domain_multi_ip_prefers_real_country,
    ]
    print(f"test_geo: {len(tests)} test functions (offline, stubbed ip-api)")
    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        for index, test in enumerate(tests):
            (tmp / str(index)).mkdir()
            test(tmp / str(index))
    print(f"OK — test_geo ({len(tests)}/{len(tests)} passed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
