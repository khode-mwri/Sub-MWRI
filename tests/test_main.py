#!/usr/bin/env python3
"""Tests for src/main.py orchestration helpers. Run: python tests/test_main.py

Covers the ordering rule (with synthetic health data), naming, the 3-failure
drop, the artifact set, the README and the fail-loud threshold. No network and
no publish: the pipeline is driven with stubs.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import main as orche  # noqa: E402

UUID = "11111111-2222-3333-4444-555555555555"


def make_entry(
    index: int,
    *,
    scheme: str = "vless",
    host: str = "1.2.3.4",
    port: int = 443,
    cc: str | None = "DE",
    ok: bool | None = None,
    ms: int | None = None,
    failures: int | None = None,
) -> dict:
    link = f"vless://{UUID.replace('1', str(index % 10))}@{host}:{port}?type=ws&security=tls#n{index}"
    health = None
    if ok is not None or failures is not None:
        health = {"ok": bool(ok), "ms": ms, "node": "ir1", "at": "2026-12-13T00:00:00Z"}
        if failures is not None:
            health["failures"] = failures
    country = None
    if cc:
        country = {"code": cc, "name": f"Country {cc}", "flag": _flag(cc)}
    return {
        "link": link,
        "key": f"key-{index}",
        "scheme": scheme,
        "host": host,
        "port": port,
        "uuid": UUID,
        "password": "",
        "method": "",
        "network": "ws",
        "tls": True,
        "sni": "h.example.com",
        "host_header": "h.example.com",
        "path": "/ws",
        "flow": "",
        "service_name": "",
        "alter_id": 0,
        "insecure": False,
        "security": "",
        "fingerprint": "",
        "reality_pbk": "",
        "reality_sid": "",
        "hostport": f"{host}:{port}",
        "country": country,
        "health": health,
        "name": "",
    }


def _flag(code: str) -> str:
    return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in code.upper())


# --------------------------------------------------------------------------- #
# ordering
# --------------------------------------------------------------------------- #


def test_ordering_groups_by_country_then_host() -> None:
    """The list is grouped by country, then host, then port — never randomised.

    There is no measurement any more, so the only ordering signal left is the data
    itself: a user scanning the list sees one country's servers together.
    """
    entries = [
        make_entry(1, host="9.9.9.1", cc="DE"),
        make_entry(2, host="1.1.1.2", cc="US"),
        make_entry(3, host="1.1.1.1", cc="US"),
        make_entry(4, host="5.5.5.5", cc="DE"),
        make_entry(5, host="8.8.8.8", cc=None),
    ]
    ordered = orche.order_entries(entries)

    assert [entry["key"] for entry in ordered] == [
        "key-4",  # DE, 5.5.5.5
        "key-1",  # DE, 9.9.9.1
        "key-3",  # US, 1.1.1.1
        "key-2",  # US, 1.1.1.2
        "key-5",  # XX (unknown country) sorts last
    ], [entry["key"] for entry in ordered]
    print("  ordering: country, then host, unknown last OK")


def test_ordering_tie_break_country_host_port() -> None:
    entries = [
        make_entry(1, ok=False, cc="US", host="1.1.1.1", port=443),
        make_entry(2, ok=False, cc="DE", host="8.8.8.8", port=443),
        make_entry(3, ok=False, cc="DE", host="1.1.1.1", port=8443),
        make_entry(4, ok=False, cc="DE", host="1.1.1.1", port=443),
        make_entry(5, ok=False, cc=None, host="0.0.0.1", port=1),  # unknown -> "XX"
    ]
    ordered = orche.order_entries(entries)
    assert [entry["key"] for entry in ordered] == ["key-4", "key-3", "key-2", "key-1", "key-5"], [
        entry["key"] for entry in ordered
    ]
    print("  ordering: (country_code, host, port) tie-break, unknown country last OK")


def test_ordering_is_deterministic_and_non_mutating() -> None:
    entries = [make_entry(i, ok=(i % 3 == 0), ms=(i * 7) % 100, host=f"9.9.{i // 250}.{i % 250}") for i in range(120)]
    snapshot = [entry["key"] for entry in entries]

    first = [entry["key"] for entry in orche.order_entries(entries)]
    for _ in range(20):
        assert [entry["key"] for entry in orche.order_entries(entries)] == first

    assert [entry["key"] for entry in entries] == snapshot, "order_entries must not mutate input"
    import random  # noqa: PLC0415 - prove shuffling the input does not change the output

    random.Random(7).shuffle(entries)
    assert [entry["key"] for entry in orche.order_entries(entries)] == first
    print("  20 identical runs + shuffled input -> identical order (no random.shuffle) OK")


# --------------------------------------------------------------------------- #
# naming
# --------------------------------------------------------------------------- #


def test_display_name() -> None:
    entry = make_entry(1, cc="DE")
    assert orche.display_name(entry, 1) == "mwri 🇩🇪 🧘🏽 1"
    assert orche.display_name(entry, 42) == "mwri 🇩🇪 🧘🏽 42"

    unknown = make_entry(2, cc=None)
    assert orche.display_name(unknown, 3) == "mwri 🧘🏽 3", "flag omitted when unknown"

    assert orche.display_name(make_entry(4, cc="FR"), 5) == "mwri 🇫🇷 امارات متحده فرانسه 🧘🏽 5"
    assert orche.display_name(make_entry(5, cc="GB"), 6) == "mwri 🇬🇧 بریتانیای سعودی 🧘🏽 6"

    empty_flag = make_entry(3, cc="DE")
    empty_flag["country"] = {"code": "DE", "name": "Germany", "flag": ""}
    assert orche.display_name(empty_flag, 4) == "mwri 🧘🏽 4"
    print("  display_name: 'mwri {flag} 🧘🏽 {n}', flag omitted when unknown OK")


def test_rename_all_numbers_in_publish_order() -> None:
    entries = [make_entry(i, cc="DE" if i % 2 == 0 else None, host=f"9.9.9.{i}") for i in range(1, 6)]
    renamed = orche.rename_all(entries)

    assert len(renamed) == 5
    names = [entry["name"] for entry in renamed]
    assert names[0] == "mwri 🧘🏽 1"  # entry 1: no country
    assert names[1] == "mwri 🇩🇪 🧘🏽 2"
    assert names[4] == "mwri 🧘🏽 5"
    assert names == [f"mwri {flag}🧘🏽 {n}".replace("  ", " ").strip() for flag, n in [
        ("", 1), ("🇩🇪 ", 2), ("", 3), ("🇩🇪 ", 4), ("", 5)
    ]], names

    # identity survives the rename; the original entry dicts are untouched
    for original, renamed_entry in zip(entries, renamed):
        assert renamed_entry["link"].startswith("vless://")
        assert original["name"] == ""
    print("  rename_all: 1-based numbering in publish order, input not mutated OK")


def test_rename_all_drops_unrenamable() -> None:
    good = make_entry(1)
    bad = make_entry(2)
    bad["link"] = "vmess://this-is-not-base64"
    renamed = orche.rename_all([bad, good])
    assert len(renamed) == 1 and renamed[0]["name"] == "mwri 🇩🇪 🧘🏽 1"
    print("  rename_all: unrenamable link dropped, numbering stays contiguous OK")


# --------------------------------------------------------------------------- #
# failure filter
# --------------------------------------------------------------------------- #


def test_build_summary_and_artifacts() -> None:
    entries = [
        make_entry(1, cc="DE"),
        make_entry(2, cc="DE", host="1.2.3.5", scheme="vmess"),
        make_entry(3, cc="US", host="1.2.3.6", scheme="trojan", ok=True, ms=30, failures=0),
        make_entry(4, cc=None, host="1.2.3.7", scheme="ss"),
    ]
    published = orche.rename_all(orche.order_entries(entries))
    summary = orche.build_summary(published, extracted=10)

    assert summary["total"] == 4
    assert "alive" not in summary and "measured" not in summary
    # no probe any more: the summary carries counts, not health
    assert summary["extracted"] == 10
    assert summary["by_country"]["DE"]["count"] == 2
    assert summary["by_country"]["DE"]["flag"] == "🇩🇪"
    assert summary["by_country"]["XX"]["count"] == 1
    assert summary["by_protocol"] == {"ss": 1, "trojan": 1, "vless": 1, "vmess": 1}
    assert summary["generated_at"].endswith("Z")

    files = orche.build_artifacts(published, summary)
    expected = {
        "all.txt",
        "all_b64.txt",
        "country/DE.txt",
        "country/US.txt",
        "country/XX.txt",
        "protocol/vless.txt",
        "protocol/vmess.txt",
        "protocol/trojan.txt",
        "protocol/ss.txt",
        "clash.yaml",
        "singbox.json",
        "meta.json",
        "sub1.txt", "sub1_sub.txt",
        "sub2.txt", "sub2_sub.txt",
        "sub3.txt", "sub3_sub.txt",
        "sub4.txt", "sub4_sub.txt",
        "sub5.txt", "sub5_sub.txt",
        "youtube.txt", "youtube_sub.txt",
    }
    assert set(files) == expected, set(files) ^ expected

    lines = files["all.txt"].splitlines()
    assert len(lines) == 4
    assert len(files["country/DE.txt"].splitlines()) == 2
    assert len(files["protocol/vless.txt"].splitlines()) == 1

    meta = json.loads(files["meta.json"])
    assert meta["total"] == 4 and meta["by_country"]["DE"]["count"] == 2

    clash = files["clash.yaml"]
    assert "proxies:" in clash and "type: select" in clash
    assert json.loads(files["singbox.json"])["outbounds"][-1]["type"] == "selector"
    print("  build_summary + build_artifacts: full artifact set (incl. classic subs), meta/dir files consistent OK")


def test_artifact_urls_and_readme() -> None:
    entries = [make_entry(1, cc="DE"), make_entry(2, cc="DE", host="1.2.3.5")]
    published = orche.rename_all(orche.order_entries(entries))
    summary = orche.build_summary(published, extracted=2)
    files = orche.build_artifacts(published, summary)
    urls = orche.artifact_urls(files)

    assert urls["all.txt"].endswith("/subs/all.txt"), urls["all.txt"]
    assert urls["country/DE.txt"].endswith("/subs/country/DE.txt")
    assert "github.io" in urls["site"]

    readme = orche.build_readme(summary, urls)
    assert readme.startswith("# Sub-MWRI")
    assert "img.shields.io/badge" in readme
    assert urls["all_b64.txt"] in readme
    assert urls["country/DE.txt"] in readme
    assert urls["protocol/vless.txt"] in readme
    assert f"`{summary['total']}`" in readme
    assert "mwri 🇩🇪 🧘🏽 1" in readme
    assert "MATCH" not in readme  # no clash internals in the README
    assert len(readme.splitlines()) > 40
    for source in orche.config.SOURCES:
        assert source in readme
    assert "\r\n" not in readme
    print("  artifact_urls + build_readme: real URLs, live numbers, shields badges OK")


# --------------------------------------------------------------------------- #
# fail-loud + dry run (stubbed pipeline)
# --------------------------------------------------------------------------- #


def test_fail_loud_publishes_nothing() -> None:
    saved = (
        orche.collect_links,
        orche.attach_countries,
        orche.build_entries,
        orche.publish_files,
        orche.write_readme,
    )
    published: list = []

    def fake_publish(*args, **kwargs):  # must never be reached
        published.append(args)
        raise AssertionError("publish must not be called below the threshold")

    def fake_readme(*args, **kwargs):
        published.append(args)
        raise AssertionError("README must not be rewritten below the threshold")

    try:
        orche.collect_links = lambda session: ([], {})
        orche.attach_countries = lambda entries: {}
        orche.build_entries = lambda links: [make_entry(i) for i in range(3)]  # < MIN_TOTAL_CONFIGS
        orche.publish_files = fake_publish
        orche.write_readme = fake_readme

        code = orche.main(["--dry-run"])
    finally:
        (
            orche.collect_links,
            orche.attach_countries,
                orche.build_entries,
            orche.publish_files,
            orche.write_readme,
        ) = saved

    assert code == 1, f"expected exit code 1 below MIN_TOTAL_CONFIGS, got {code}"
    assert published == [], "nothing may be published or written"
    print(f"  fail-loud: 3 < {orche.config.MIN_TOTAL_CONFIGS} -> exit 1, publish/README skipped OK")


def test_dry_run_above_threshold(tmp: Path) -> None:
    saved = (orche.collect_links, orche.attach_countries, orche.build_entries)
    try:
        orche.collect_links = lambda session: (["vless://x"], {})
        orche.attach_countries = lambda entries: {}
        orche.build_entries = lambda links: [make_entry(i, host=f"9.9.9.{i}") for i in range(60)]
        code = orche.main(["--dry-run", "--out-dir", str(tmp)])
    finally:
        (orche.collect_links, orche.attach_countries, orche.build_entries) = saved

    assert code == 0, f"expected 0, got {code}"
    written = sorted(path.relative_to(tmp).as_posix() for path in tmp.rglob("*") if path.is_file())
    assert "all.txt" in written and "meta.json" in written and "clash.yaml" in written
    assert any(path.startswith("country/") for path in written)
    # The artifact set is exactly the contract's: all + all_b64, one file per
    # country and per protocol, the two client formats and meta.json — no
    # per-config file. 60 configs, all "DE"/vless -> 7 files plus the classic
    # five region sub pairs (DE capped at 30 in sub1, rest in sub5).
    assert set(written) == {
        "all.txt",
        "all_b64.txt",
        "clash.yaml",
        "country/DE.txt",
        "meta.json",
        "protocol/vless.txt",
        "singbox.json",
        "sub1.txt", "sub1_sub.txt",
        "sub2.txt", "sub2_sub.txt",
        "sub3.txt", "sub3_sub.txt",
        "sub4.txt", "sub4_sub.txt",
        "sub5.txt", "sub5_sub.txt",
        "youtube.txt", "youtube_sub.txt",
    }, written
    assert len((tmp / "all.txt").read_text(encoding="utf-8").splitlines()) == 60
    meta = json.loads((tmp / "meta.json").read_text(encoding="utf-8"))
    assert meta["total"] == 60
    print(f"  dry run above threshold: {len(written)} artifacts written to a temp dir, exit 0 OK")


def test_classic_subs_split() -> None:
    def entry(code: str, i: int) -> dict:
        return {"link": f"{code}-{i}", "country": {"code": code}, "scheme": "vless"}

    entries = (
        [entry("DE", i) for i in range(100)]      # cap 30 in sub1
        + [entry("NL", i) for i in range(50)]     # cap 30 in sub1
        + [entry("US", i) for i in range(150)]    # cap 100 in sub2
        + [entry("JP", i) for i in range(40)]     # cap 30 in sub3
        + [entry("AL", i) for i in range(14)]     # all in sub4
        + [entry("EE", i) for i in range(32)]     # cap 30 in sub4
        + [entry("IR", i) for i in range(10)]     # unlisted -> sub5
        + [entry("ZZ", i) for i in range(10)]     # CDN -> sub5
    )
    chunks = orche.region_chunks(entries)
    assert [len(chunk) for chunk in chunks] == [60, 100, 30, 44, 172]
    flat = [item["link"] for chunk in chunks for item in chunk]
    assert sorted(flat) == sorted(e["link"] for e in entries), "nothing dropped/duplicated"
    assert sum(1 for e in chunks[0] if e["country"]["code"] == "DE") == 30
    assert all(e["country"]["code"] in ("AL", "EE") for e in chunks[3])

    summary = orche.chunk_summary(entries)
    assert [chunk["count"] for chunk in summary] == [60, 100, 30, 44, 172]
    assert [chunk["name"] for chunk in summary] == ["sub1", "sub2", "sub3", "sub4", "sub5"]
    assert summary[0]["label"] == "اروپا" and summary[3]["label"] == "اروپای محدود"

    # names renumber 1..N inside each classic sub
    import urllib.parse as _up
    published = []
    for i, code in enumerate(["DE", "NL", "US", "JP", "AL", "IR"] * 3):
        e = make_entry(i + 1, cc=code, host=f"9.9.8.{i + 1}")
        e["name"] = orche.display_name(e, 1000 + i)
        e["link"] = orche.extract.rename_config(e["link"], e["name"])
        published.append(e)
    files = orche.build_artifacts(published, orche.build_summary(published, extracted=len(published)))
    for sub in range(1, 6):
        names = [_up.unquote(line.split("#")[-1]) for line in files[f"sub{sub}.txt"].splitlines() if line.strip()]
        numbers = [int(name.rsplit(" ", 1)[-1]) for name in names]
        assert numbers == list(range(1, len(names) + 1)), (sub, numbers)
    print("  classic subs: region split with per-country caps OK")


def main() -> int:
    tests = [
        test_ordering_groups_by_country_then_host,
        test_ordering_tie_break_country_host_port,
        test_ordering_is_deterministic_and_non_mutating,
        test_display_name,
        test_rename_all_numbers_in_publish_order,
        test_rename_all_drops_unrenamable,
        test_build_summary_and_artifacts,
        test_classic_subs_split,
        test_artifact_urls_and_readme,
        test_fail_loud_publishes_nothing,
    ]
    print(f"test_main: {len(tests) + 1} test functions (stubbed pipeline, no network)")
    for test in tests:
        test()
    with tempfile.TemporaryDirectory() as raw_tmp:
        test_dry_run_above_threshold(Path(raw_tmp))
    print(f"OK — test_main ({len(tests) + 1}/{len(tests) + 1} passed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
