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

CHUNK_SIZE: int = 300
#: classic layout: sub1..sub4 hold CHUNK_SIZE each, the rest goes to sub5
MAX_STANDARD_SUBS: int = 4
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
