#!/usr/bin/env python3
"""Publish the generated subscriptions to an orphan branch.

`main` stays ~1 MB forever: generated artifacts never enter its history.  Every
run rebuilds one tree with git plumbing (``hash-object`` / ``mktree`` /
``commit-tree``) and force-pushes it to ``refs/heads/subs``.  The branch therefore
always has exactly one commit (no parent), so no amount of cron runs can grow the
repository.  Clients still get plain raw.githubusercontent.com URLs.

Run it from inside the repository checkout (the workflow does); it only ever
creates git objects, it never touches the index, the working tree or `main`.
"""

from __future__ import annotations

import base64
import os
import subprocess
from collections.abc import Mapping
from typing import Any

DEFAULT_REPOSITORY = "khode-mwri/Sub-MWRI"
BRANCH = "subs"

#: config key actions/checkout stores its credential under
EXTRAHEADER_KEY = "http.https://github.com/.extraheader"
_FILE_MODE = "100644"
_DIR_MODE = "040000"

_COMMIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "sub-mwri",
    "GIT_AUTHOR_EMAIL": "sub-mwri@users.noreply.github.com",
    "GIT_COMMITTER_NAME": "sub-mwri",
    "GIT_COMMITTER_EMAIL": "sub-mwri@users.noreply.github.com",
}

# The artifacts every run produces (used by the CLI helper at the bottom only).
ARTIFACTS = (
    "all.txt",
    "all_b64.txt",
    "clash.yaml",
    "singbox.json",
    "meta.json",
    "country/<CC>.txt",
    "protocol/<scheme>.txt",
)


# --------------------------------------------------------------------------- #
# git runner (single choke point, so tests can monkeypatch it)
# --------------------------------------------------------------------------- #


def _run(
    args: list[str],
    *,
    input: bytes | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> str:
    """Run ``git <args>`` and return stdout.

    Raises ``RuntimeError`` whose message contains the command output, so the
    workflow fails loudly with a readable reason instead of a stack of git noise.
    """
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)

    try:
        proc = subprocess.run(
            ["git", *args],
            input=input,
            cwd=cwd,
            env=full_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:  # git missing / not runnable
        raise RuntimeError(f"`git {args[0] if args else ''}` could not run: {exc}") from exc

    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        output = (stdout + stderr).strip() or "<no output>"
        raise RuntimeError(
            f"`git {' '.join(args)}` failed with exit code {proc.returncode}:\n{output}"
        )
    return stdout


def _has_persisted_extraheader() -> bool:
    """True when the checkout already stored an Authorization header for GitHub.

    ``actions/checkout`` writes one into the repository config. Adding a second copy
    through ``GIT_CONFIG_*`` sends two Authorization headers, and GitHub rejects the
    push with ``remote: Duplicate header: "Authorization"``.
    """
    try:
        completed = subprocess.run(
            ["git", "config", "--get", EXTRAHEADER_KEY],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        return False
    return completed.returncode == 0 and bool(completed.stdout.strip())


def _push_env() -> dict[str, str]:
    """Auth for ``git push`` without ever putting the token on the command line.

    ``actions/checkout`` already stores a credential header, so this is only a
    fallback for runs started by hand with ``GITHUB_TOKEN`` exported.  Passing it
    through ``GIT_CONFIG_*`` keeps it out of argv and out of error output.
    """
    # Never duplicate the header actions/checkout already persisted.
    if _has_persisted_extraheader():
        return {}

    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": EXTRAHEADER_KEY,
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }


# --------------------------------------------------------------------------- #
# repository identity / URLs
# --------------------------------------------------------------------------- #


def repository() -> str:
    """``owner/repo`` from the environment, never hard-coded in the output."""
    slug = (os.environ.get("GITHUB_REPOSITORY") or "").strip().strip("/")
    owner, sep, name = slug.partition("/")
    if not sep or not owner or not name:
        return DEFAULT_REPOSITORY
    return f"{owner}/{name}"


def _owner_repo() -> tuple[str, str]:
    owner, _, name = repository().partition("/")
    return owner, name


def _branch() -> str:
    return (os.environ.get("SUBS_BRANCH") or "").strip() or BRANCH


def _clean_path(path: str) -> str:
    cleaned = str(path).replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"unsafe path: {path!r}")
    return "/".join(parts)


def raw_url(path: str, branch: str | None = None) -> str:
    """Raw URL of a generated artifact, e.g. ``.../subs/country/DE.txt``."""
    owner, repo = _owner_repo()
    ref = branch or _branch()
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{_clean_path(path)}"


def page_url(path: str = "docs/index.html") -> str:
    """GitHub Pages URL; ``docs/`` is the publishing source, so it is stripped."""
    owner, repo = _owner_repo()
    cleaned = _clean_path(path)
    if cleaned == "docs":
        cleaned = ""
    elif cleaned.startswith("docs/"):
        cleaned = cleaned[len("docs/") :]
    host = f"https://{owner}.github.io"
    base = host if repo.lower() == f"{owner.lower()}.github.io" else f"{host}/{repo}"
    if cleaned in ("", "index.html"):
        return f"{base}/"
    return f"{base}/{cleaned}"


# --------------------------------------------------------------------------- #
# tree building (plumbing only)
# --------------------------------------------------------------------------- #


def _as_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    text = str(value)
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    return text.replace("\r\n", "\n").encode("utf-8")


def _hash_blob(data: bytes) -> str:
    sha = _run(["hash-object", "-w", "--stdin"], input=data).strip()
    if not sha:
        raise RuntimeError("git hash-object returned no object id")
    return sha


def _write_tree(node: dict[str, Any]) -> str:
    """Recursively ``git mktree`` the nested mapping, children first."""
    entries: list[tuple[bytes, str]] = []
    for name in sorted(node):
        value = node[name]
        sort_key = name.encode("utf-8")
        if isinstance(value, dict):
            entries.append((sort_key + b"/", f"{_DIR_MODE} tree {_write_tree(value)}\t{name}"))
        else:
            entries.append((sort_key, f"{_FILE_MODE} blob {value}\t{name}"))
    # git orders a directory as if its name ended in "/" (byte 0x2f).
    entries.sort(key=lambda entry: entry[0])
    payload = b"".join(entry.encode("utf-8") + b"\0" for _, entry in entries)
    tree = _run(["mktree", "-z"], input=payload).strip()
    if not tree:
        raise RuntimeError("git mktree returned no tree id")
    return tree


def _build_tree(files: Mapping[str, Any]) -> str:
    root: dict[str, Any] = {}
    for raw_path, value in files.items():
        parts = _clean_path(raw_path).split("/")
        node = root
        for part in parts[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            elif not isinstance(child, dict):
                raise ValueError(f"{raw_path!r}: directory collides with a file")
            node = child
        leaf = parts[-1]
        if isinstance(node.get(leaf), dict):
            raise ValueError(f"{raw_path!r}: file collides with a directory")
        node[leaf] = _hash_blob(_as_bytes(value))
    return _write_tree(root)


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #


def unchanged(files: Mapping[str, Any], branch: str = BRANCH) -> bool:
    """True when the branch tree already equals what ``publish(files)`` would build.

    Lets the workflow skip a pointless force-push (and a pointless churn of the
    raw/CDN caches).  Returns False whenever anything is uncertain.
    """
    if branch in ("main", "master"):
        raise ValueError("refusing to treat main as an artifact branch")
    try:
        ref, tree = _existing(branch)
        if not ref or not tree:
            return False
        return tree == _build_tree(files)
    except (RuntimeError, OSError, ValueError):
        return False


def _rev_parse(rev: str) -> str:
    try:
        return _run(["rev-parse", "--verify", "--quiet", rev]).strip()
    except RuntimeError:
        return ""


def _existing(branch: str) -> tuple[str | None, str | None]:
    """``(ref, tree)`` of the artifact branch, wherever git keeps it."""
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}", f"origin/{branch}"):
        tree = _rev_parse(f"{ref}^{{tree}}")
        if tree:
            return ref, tree
    return None, None


def publish(files: Mapping[str, Any], branch: str = BRANCH, message: str = "") -> str:
    """Publish ``files`` ({relative_path: text}) as the single commit of ``branch``.

    The commit has no parent and is force-pushed, so the branch is replaced, not
    extended: one commit, fixed size, forever.  Returns the commit sha — the newest
    sha, or the already-published one when the tree did not change (no push, no
    churn, same sha the clients are already served).
    """
    if branch in ("main", "master") or not branch:
        raise ValueError(f"refusing to force-push generated artifacts to {branch!r}")
    if not files:
        raise ValueError("refusing to publish an empty artifact set")

    tree = _build_tree(files)
    ref, current_tree = _existing(branch)
    if ref and current_tree == tree:
        commit = _rev_parse(ref)
        if commit:
            return commit

    note = (message or "").strip() or f"subs: {len(files)} files"
    commit = _run(
        ["commit-tree", tree, "-F", "-"],
        input=(note.rstrip("\n") + "\n").encode("utf-8"),
        env=_COMMIT_IDENTITY,
    ).strip()
    if not commit:
        raise RuntimeError("git commit-tree returned no commit id")

    _run(["push", "--force", "origin", f"{commit}:refs/heads/{branch}"], env=_push_env())
    return commit


def main(argv: list[str] | None = None) -> int:
    """Tiny CLI: print the URLs that go into the README / docs."""
    args = list(argv or [])
    if args and args[0] in ("-h", "--help"):
        print("usage: python -m src.publish [--page]")
        return 0
    if args and args[0] == "--page":
        print(page_url("docs/index.html"))
        return 0
    for artifact in ARTIFACTS:
        print(f"{artifact}\t{raw_url(artifact)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
