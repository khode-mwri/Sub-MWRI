"""Static configuration for the Sub-MWRI generator (owner: core).

Every constant here is part of CONTRACT.md; nothing else belongs in this module.
`OWNER` / `REPO` are derived from the environment so a fork publishes to its own
repository instead of the stale, 404-ing `imTruck/MWRI`.
"""

from __future__ import annotations

import os

# Upstream subscription sources. Kept byte-for-byte from the previous
# single-file implementation so the crawl surface does not change.
SOURCES: list[str] = [
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/BLACK_VLESS_RUS.txt",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/BLACK_SS+All_RUS.txt",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/refs/heads/main/BLACK_VLESS_RUS_mobile.txt",
    "https://sub.iampedi5.live/sub/base64.txt",
    "https://raw.githubusercontent.com/Efration/ZerondOne/refs/heads/main/ZerondOne.txt",
    "https://raw.githubusercontent.com/iampedii/whitedns-sub/refs/heads/main/base64.txt",
    "https://raw.githubusercontent.com/CNT-Cafe/Public-Configs/main/%E2%9C%A7%20Public%20Configs",
    "https://freekeys.org/api/v1/keys?protocol=vless,ss,trojan,hysteria2&country=DE&format=plain&limit=100",
    "https://raw.githubusercontent.com/morpheusadam/v2ray-config/main/subs/bundles/iran.txt",
    "https://shadowmere.xyz/api/b64sub/",
    "https://raw.githubusercontent.com/0xRadikal/Free-v2ray-Configs/main/top100.txt",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/Vless-Reality-White-Lists-Rus-Mobile.txt",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/WHITE-CIDR-RU-all.txt",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/main/BLACK_SS_WEAK_DPI_RUS.txt",
]

NAME_PREFIX: str = "mwri"
EMOJI: str = "🧘🏽"

#: Joke display names by country code, shown after the flag in config names.
NAME_OVERRIDES: dict[str, str] = {
    "FR": "امارات متحده فرانسه",
    "GB": "بریتانیای سعودی",
}

CHUNK_SIZE: int = 300
MAX_STANDARD_SUBS: int = 4

#: Classic subs are region based. Each group lists country codes in display
#: order with a per-country cap, so one huge country (DE/NL/US) cannot fill a
#: whole subscription. Anything over a cap, plus every country not listed
#: here (CDN/unknown/Iran/Africa/Oceania/...), lands in sub5. Every config
#: appears in exactly one classic sub.
CLASSIC_GROUPS: list[dict] = [
    {
        "name": "sub1",
        "label": "اروپا",
        "caps": {
            "DE": 30, "NL": 30, "FR": 30, "GB": 30, "SE": 30, "FI": 30,
            "CH": 25, "PL": 25, "IT": 25, "ES": 20, "IE": 15, "AT": 15,
        },
    },
    {
        "name": "sub2",
        "label": "قاره آمریکا",
        "caps": {
            "US": 100, "CA": 50, "MX": 30, "BR": 30, "CL": 30, "AR": 30,
            "CO": 30, "PE": 30, "UY": 30, "EC": 30, "BO": 30, "PY": 30,
            "VE": 30, "CR": 30, "PA": 30, "GT": 30, "DO": 30, "PR": 30,
        },
    },
    {
        "name": "sub3",
        "label": "آسیا",
        "caps": {
            "JP": 30, "SG": 30, "KR": 30, "HK": 30, "TR": 30, "IL": 30,
            "AE": 30, "IN": 30, "TW": 30, "KZ": 30, "VN": 30, "ID": 30,
            "LK": 30, "PH": 30, "KH": 30, "TJ": 30, "GE": 30, "TM": 30,
            "NP": 30, "MY": 30, "TH": 30, "UZ": 30, "AM": 30, "AZ": 30,
            "QA": 30, "SA": 30, "KW": 30, "OM": 30, "BH": 30, "JO": 30,
            "LB": 30, "PK": 30, "BD": 30, "MM": 30, "LA": 30, "BN": 30,
            "MN": 30, "KG": 30, "AF": 30, "IQ": 30, "SY": 30, "YE": 30,
            "PS": 30, "BT": 30, "MV": 30, "MO": 30,
        },
    },
    {
        "name": "sub4",
        "label": "اروپای محدود",
        "caps": {
            "RU": 50, "EE": 30, "BG": 30, "LV": 30, "LT": 30, "RS": 30,
            "AL": 30, "MD": 30, "IS": 30, "CZ": 30, "LU": 30, "ME": 30,
            "RO": 30, "HU": 30, "SK": 30, "BY": 30, "UA": 30, "CY": 30,
            "GR": 30, "HR": 30, "PT": 30, "SI": 30, "NO": 20, "DK": 20,
            "BE": 20, "BA": 30, "MK": 30, "XK": 30, "MT": 30, "AD": 30,
            "MC": 30, "SM": 30, "LI": 30, "VA": 30,
        },
    },
    {"name": "sub5", "label": "بقیه", "caps": {}},
]

#: Countries where YouTube serves no ads (no monetised market), plus Russia
#: where Google paused YouTube ads in 2022. The youtube sub collects every
#: config from these countries, Albania first (best pick), for ad-free
#: YouTube. Order is display order inside the sub.
YOUTUBE_NO_ADS_COUNTRIES: list[str] = [
    "AL", "AD", "MC", "MM", "BT", "ET", "BS", "BZ", "CU", "SY", "RU",
]
TIMEOUT: int = 20

# Fail-loud threshold: below this the run exits non-zero and publishes nothing.
MIN_TOTAL_CONFIGS: int = 50



# Orphan branch that holds the generated artifacts (one commit, force-pushed).
OUTPUT_BRANCH: str = "subs"

_DEFAULT_REPOSITORY: str = "khode-mwri/Sub-MWRI"


def _derive_owner_repo(raw: str | None = None) -> tuple[str, str]:
    """`owner/repo` from GITHUB_REPOSITORY, falling back to the canonical repo.

    Never raises: a malformed environment variable must not break a run.
    """
    candidate = raw if raw is not None else os.environ.get("GITHUB_REPOSITORY", "")
    candidate = (candidate or "").strip()
    if not candidate or "/" not in candidate:
        candidate = _DEFAULT_REPOSITORY

    owner, _, repo = candidate.partition("/")
    owner = owner.strip()
    repo = repo.strip().strip("/")

    if not owner or not repo:
        owner, _, repo = _DEFAULT_REPOSITORY.partition("/")

    return owner, repo


OWNER, REPO = _derive_owner_repo()
