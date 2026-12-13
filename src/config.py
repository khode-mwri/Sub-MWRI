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
    "https://raw.githubusercontent.com/wearexstack/xstack/main/sub",
    "https://raw.githubusercontent.com/igareck/vpn-configs-for-russia/refs/heads/main/Base64/WHITE-CIDR-RU-all-base64.txt",
    "https://sub.iampedi5.live/sub/base64.txt",
    "https://raw.githubusercontent.com/Efration/ZerondOne/refs/heads/main/ZerondOne.txt",
    "https://raw.githubusercontent.com/iampedii/whitedns-sub/refs/heads/main/base64.txt",
]

NAME_PREFIX: str = "mwri"
EMOJI: str = "🧘🏽"

CHUNK_SIZE: int = 300
TIMEOUT: int = 20

# Fail-loud threshold: below this the run exits non-zero and publishes nothing.
MIN_TOTAL_CONFIGS: int = 50

# Hard cap on check-host.net probes per run (see src/health.py).
HEALTH_BUDGET_PER_RUN: int = 40

# Iranian check-host.net node ids (Tehran, Isfahan, Shiraz, Qom).
IRAN_NODES: list[str] = ["ir1", "ir2", "ir3", "ir4", "ir5", "ir6", "ir7", "ir8"]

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
