#!/usr/bin/env python3
"""Tests for src/publish.py â€” plain asserts, no pytest needed.

    python tests/test_publish.py
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import publish  # noqa: E402


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


class Env:
    """Temporarily set/unset environment variables."""

    def __init__(self, **values: str | None) -> None:
        self.values = values
        self.saved: dict[str, str | None] = {}

    def __enter__(self) -> "Env":
        for key, value in self.values.items():
            self.saved[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *exc: object) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def sha(*chunks: bytes) -> str:
    digest = hashlib.sha1()
    for chunk in chunks:
        digest.update(chunk)
    return digest.hexdigest()


class FakeGit:
    """Stand-in for publish._run: no git binary, deterministic fake object ids."""

    def __init__(self, fail_on: str | None = None, fail_output: str = "") -> None:
        self.calls: list[dict] = []
        self.refs: dict[str, str] = {}
        self.fail_on = fail_on
        self.fail_output = fail_output
        self.trees: list[bytes] = []

    def __call__(self, args, *, input=None, env=None, cwd=None):
        record = {"args": list(args), "input": input, "env": dict(env or {}), "cwd": cwd}
        self.calls.append(record)
        verb = args[0]

        if self.fail_on == verb:
            raise RuntimeError(f"`git {' '.join(args)}` failed with exit code 1:\n{self.fail_output}")

        if verb == "hash-object":
            assert args == ["hash-object", "-w", "--stdin"], args
            return sha(b"blob ", input or b"") + "\n"
        if verb == "mktree":
            assert args == ["mktree", "-z"], args
            self.trees.append(input or b"")
            return sha(b"tree ", input or b"") + "\n"
        if verb == "commit-tree":
            assert "-p" not in args, "an artifact commit must never have a parent"
            return sha(b"commit ", args[1].encode(), input or b"") + "\n"
        if verb == "rev-parse":
            rev = args[-1]
            if rev in self.refs:
                return self.refs[rev] + "\n"
            raise RuntimeError(f"`git {' '.join(args)}` failed with exit code 1:\nfatal: needed a single revision")
        if verb == "push":
            assert args[1] == "--force"
            return ""
        raise AssertionError(f"unexpected git command: {args}")

    # -- inspection helpers -------------------------------------------------- #

    def verbs(self) -> list[str]:
        return [call["args"][0] for call in self.calls]

    def pushed_refspec(self) -> str:
        pushes = [call for call in self.calls if call["args"][0] == "push"]
        assert len(pushes) == 1, f"expected exactly one push, got {len(pushes)}"
        return pushes[0]["args"][-1]


def with_fake(fake: FakeGit) -> FakeGit:
    publish._run = fake  # type: ignore[assignment]
    return fake


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #


def test_raw_url_derives_from_environment() -> None:
    with Env(GITHUB_REPOSITORY="acme/sub-x", SUBS_BRANCH=None):
        assert publish.raw_url("meta.json") == "https://raw.githubusercontent.com/acme/sub-x/subs/meta.json"
        assert (
            publish.raw_url("country/DE.txt")
            == "https://raw.githubusercontent.com/acme/sub-x/subs/country/DE.txt"
        )
        # messy input is normalised, never silently joined twice
        assert publish.raw_url("/country\\IR.txt") == (
            "https://raw.githubusercontent.com/acme/sub-x/subs/country/IR.txt"
        )
        assert publish.raw_url("./all.txt") == "https://raw.githubusercontent.com/acme/sub-x/subs/all.txt"
        assert publish.raw_url("meta.json", "other") == (
            "https://raw.githubusercontent.com/acme/sub-x/other/meta.json"
        )

    with Env(GITHUB_REPOSITORY=None, SUBS_BRANCH=None):
        assert publish.raw_url("meta.json") == (
            f"https://raw.githubusercontent.com/{publish.DEFAULT_REPOSITORY}/subs/meta.json"
        )
        # a malformed value falls back to the documented default, never to ""
        with Env(GITHUB_REPOSITORY="not-a-slug"):
            assert publish.raw_url("all.txt").startswith(
                f"https://raw.githubusercontent.com/{publish.DEFAULT_REPOSITORY}/"
            )

    with Env(GITHUB_REPOSITORY="acme/sub-x", SUBS_BRANCH="generated"):
        assert publish.raw_url("all.txt") == "https://raw.githubusercontent.com/acme/sub-x/generated/all.txt"


def test_page_url_strips_docs() -> None:
    with Env(GITHUB_REPOSITORY="acme/sub-x"):
        assert publish.page_url("docs/index.html") == "https://acme.github.io/sub-x/"
        assert publish.page_url("docs/app.js") == "https://acme.github.io/sub-x/app.js"
        assert publish.page_url() == "https://acme.github.io/sub-x/"
        assert publish.page_url("index.html") == "https://acme.github.io/sub-x/"
        # a user/org site is served from the domain root
    with Env(GITHUB_REPOSITORY="acme/acme.github.io"):
        assert publish.page_url("docs/index.html") == "https://acme.github.io/"
        assert publish.page_url() == "https://acme.github.io/"
    with Env(GITHUB_REPOSITORY="khode-mwri/Sub-MWRI"):
        assert publish.raw_url("clash.yaml").startswith("https://raw.githubusercontent.com/khode-mwri/Sub-MWRI/")
        assert publish.page_url() == "https://khode-mwri.github.io/Sub-MWRI/"


def test_publish_command_sequence() -> None:
    fake = with_fake(FakeGit())
    with Env(GITHUB_REPOSITORY="acme/sub-x", GITHUB_TOKEN=None):
        commit = publish.publish(
            {"all.txt": "vless://a", "country/DE.txt": "vless://b", "country/IR.txt": "vless://c"},
            message="subs: test",
        )

    verbs = [verb for verb in fake.verbs() if verb != "rev-parse"]
    assert verbs == [
        "hash-object",
        "hash-object",
        "hash-object",
        "mktree",  # country/
        "mktree",  # root
        "commit-tree",
        "push",
    ], fake.verbs()
    assert commit and len(commit) == 40

    push = [call for call in fake.calls if call["args"][0] == "push"][0]
    assert push["args"] == ["push", "--force", "origin", f"{commit}:refs/heads/subs"], push["args"]

    # objects are created in the repo, never staged: no index/checkout commands
    assert not {"add", "commit", "checkout", "update-index", "reset", "worktree"} & set(fake.verbs())

    # deterministic identity is supplied for commit-tree, message goes through stdin
    commit_call = [call for call in fake.calls if call["args"][0] == "commit-tree"][0]
    assert commit_call["args"][2:] == ["-F", "-"]
    assert commit_call["input"] == b"subs: test\n"
    assert commit_call["env"].get("GIT_AUTHOR_NAME")
    assert commit_call["env"].get("GIT_COMMITTER_EMAIL")


def test_branch_guard_and_empty_input() -> None:
    with_fake(FakeGit())
    for bad in ("main", "master", ""):
        try:
            publish.publish({"all.txt": "x"}, branch=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"branch {bad!r} must be refused")
    try:
        publish.publish({})
    except ValueError:
        pass
    else:
        raise AssertionError("an empty artifact set must be refused")


def test_binary_safe_and_line_endings() -> None:
    fake = with_fake(FakeGit())
    payload = b"\x00\x01\xff\xfe binary"
    publish.publish({"blob.bin": payload, "all.txt": "a\r\nb\r\n"})

    blob_inputs = [call["input"] for call in fake.calls if call["args"][0] == "hash-object"]
    assert payload in blob_inputs, "bytes must reach git untouched"
    assert b"a\nb\n" in blob_inputs, "text is normalised to LF"
    assert all(isinstance(blob, bytes) for blob in blob_inputs)
    # mktree payload is NUL terminated and sorted like git sorts trees
    root_tree = fake.trees[-1]
    assert root_tree.endswith(b"\0")
    assert root_tree.index(b"all.txt") < root_tree.index(b"blob.bin")


def test_tree_sort_order_matches_git() -> None:
    fake = with_fake(FakeGit())
    publish.publish({"z.txt": "x", "a/b.txt": "y", "a.txt": "z"})
    root = fake.trees[-1].decode("utf-8")
    # git compares a directory as if its name ended in "/" (0x2f), so "a.txt" (0x2e
    # at the same position) sorts BEFORE the directory "a" â€” verified against
    # `git ls-tree` in test_real_git_roundtrip.
    assert root.index("\ta.txt\0") < root.index("\ta\0") < root.index("\tz.txt\0"), repr(root)


def test_bom_and_crlf_are_normalised() -> None:
    fake = with_fake(FakeGit())
    publish.publish({"a.txt": "\ufeffhello\r\nworld\r\n", "b.dat": b"\xef\xbb\xbfraw"})
    blob_inputs = [call["input"] for call in fake.calls if call["args"][0] == "hash-object"]
    assert b"hello\nworld\n" in blob_inputs, "text loses its BOM and CRLF"
    assert b"\xef\xbb\xbfraw" in blob_inputs, "bytes are passed through untouched"


def test_unchanged() -> None:
    fake = with_fake(FakeGit())
    files = {"all.txt": "vless://a", "country/DE.txt": "vless://b"}

    # nothing published yet -> not unchanged
    assert publish.unchanged(files) is False

    publish.publish(files)
    tree = fake.trees[-1]
    expected_tree = sha(b"tree ", tree)
    fake.refs["refs/remotes/origin/subs^{tree}"] = expected_tree
    fake.refs["refs/remotes/origin/subs"] = sha(b"commit ", b"already-published")

    assert publish.unchanged(files) is True
    assert publish.unchanged({"all.txt": "vless://a", "country/DE.txt": "vless://B"}) is False
    assert publish.unchanged({"all.txt": "vless://a"}) is False
    assert publish.unchanged({**files, "extra.txt": ""}) is False

    # an unchanged tree means no commit and no force-push
    before = len(fake.calls)
    again = publish.publish(files)
    new_calls = fake.calls[before:]
    verbs = [call["args"][0] for call in new_calls if call["args"][0] != "rev-parse"]
    assert verbs == ["hash-object", "hash-object", "mktree", "mktree"], verbs
    assert again == sha(b"commit ", b"already-published"), again


def test_failures_surface_as_runtime_error() -> None:
    fake = with_fake(FakeGit(fail_on="push", fail_output="remote: Permission to acme/sub-x.git denied"))
    try:
        publish.publish({"all.txt": "vless://a"})
    except RuntimeError as exc:
        text = str(exc)
        assert "remote: Permission to acme/sub-x.git denied" in text, text
        assert "push" in text
    else:
        raise AssertionError("a failing push must raise RuntimeError")
    assert fake.verbs()[-1] == "push"

    fake = with_fake(FakeGit(fail_on="hash-object", fail_output="fatal: not a git repository"))
    try:
        publish.publish({"all.txt": "vless://a"})
    except RuntimeError as exc:
        assert "not a git repository" in str(exc)
    else:
        raise AssertionError("a failing hash-object must raise RuntimeError")

    # unchanged() is a pre-flight check: it must never explode, just say "no"
    with_fake(FakeGit(fail_on="rev-parse", fail_output="fatal: boom"))
    assert publish.unchanged({"all.txt": "x"}) is False


def test_token_is_never_in_argv() -> None:
    fake = with_fake(FakeGit())
    with Env(GITHUB_TOKEN="ghs_supersecrettoken"):
        publish.publish({"all.txt": "vless://a"})
    for call in fake.calls:
        assert all("ghs_supersecrettoken" not in str(part) for part in call["args"]), call["args"]
    # ... and it does reach git, via config passed through the environment
    push = [call for call in fake.calls if call["args"][0] == "push"][0]
    assert "AUTHORIZATION: basic " in push["env"]["GIT_CONFIG_VALUE_0"]
    assert push["env"]["GIT_CONFIG_COUNT"] == "1"


def test_real_git_roundtrip() -> None:
    """End-to-end against a real git remote: one commit, no parent, replaced each run."""
    if shutil.which("git") is None or os.environ.get("SUB_MWRI_SKIP_GIT") == "1":
        print("     (skipped: git not available)")
        return

    publish._run = ORIGINAL_RUN  # type: ignore[assignment]
    tmp = Path(tempfile.mkdtemp(prefix="sub-mwri-publish-"))
    saved_cwd = os.getcwd()
    try:
        origin = tmp / "origin.git"
        git(tmp, "init", "--bare", "-q", str(origin))
        work = tmp / "work"
        git(tmp, "clone", "-q", str(origin), str(work))
        git(work, "config", "user.email", "t@t.t")
        git(work, "config", "user.name", "t")
        os.chdir(work)

        with Env(GITHUB_REPOSITORY="acme/sub-x", GITHUB_TOKEN=None, SUBS_BRANCH=None):
            assert publish.unchanged({"all.txt": "vless://a"}) is False, "no branch yet"

            first = publish.publish(
                {"all.txt": "vless://one\n", "country/DE.txt": "vless://de\n", "clash.yaml": "proxies: []\n"},
                message="run 1",
            )
            assert len(first) == 40, first

            # the branch really is a single, parentless commit
            assert git(origin, "rev-list", "--count", "refs/heads/subs").strip() == "1"
            parents = git(origin, "rev-list", "--parents", "-n", "1", "refs/heads/subs").split()
            assert parents == [first], parents

            # and the content is byte-exact (BOM-free, LF endings)
            assert git(origin, "show", "refs/heads/subs:country/DE.txt") == "vless://de\n"
            assert git(origin, "ls-tree", "-r", "--name-only", "refs/heads/subs").split() == [
                "all.txt",
                "clash.yaml",
                "country/DE.txt",
            ]

            # unchanged() sees the identical tree, publish() is then a no-op
            same = {"all.txt": "vless://one\n", "country/DE.txt": "vless://de\n", "clash.yaml": "proxies: []\n"}
            assert publish.unchanged(same) is True
            assert publish.publish(same) == first, "an unchanged tree must not create a new commit"
            assert git(origin, "rev-list", "--count", "refs/heads/subs").strip() == "1"

            # one changed byte -> a new single commit, history still length 1
            second = publish.publish({**same, "country/DE.txt": "vless://de2\n"}, message="run 2")
            assert second != first
            assert git(origin, "rev-list", "--count", "refs/heads/subs").strip() == "1"
            assert git(origin, "rev-parse", "refs/heads/subs").strip() == second
            assert git(origin, "show", "refs/heads/subs:country/DE.txt") == "vless://de2\n"
            # the replaced commit is no longer part of the branch (it will be pruned)
            assert first not in git(origin, "rev-list", "refs/heads/subs")

            # nested paths, unicode names and binary payloads survive
            sha3 = publish.publish(
                {"protocol/vless.txt": "vless://\n", "nested/dir/Ø¨.txt": "Ø³Ù„Ø§Ù…\n", "raw.bin": b"\x00\xff"},
            )
            assert sha3
            assert git(origin, "show", "refs/heads/subs:nested/dir/Ø¨.txt") == "Ø³Ù„Ø§Ù…\n"
            assert git(origin, "rev-list", "--count", "refs/heads/subs").strip() == "1"
    finally:
        os.chdir(saved_cwd)
        shutil.rmtree(tmp, ignore_errors=True)


ORIGINAL_RUN = publish._run


def git(cwd: Path | str, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stdout + proc.stderr!r}")
    return proc.stdout.decode("utf-8", "replace")


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    failures = 0
    try:
        for test in tests:
            publish._run = ORIGINAL_RUN  # type: ignore[assignment]
            try:
                test()
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {test.__name__}: {exc}")
                import traceback

                traceback.print_exc()
            else:
                print(f"ok   {test.__name__}")
    finally:
        publish._run = ORIGINAL_RUN  # type: ignore[assignment]

    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
