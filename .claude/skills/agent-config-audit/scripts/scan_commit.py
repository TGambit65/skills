#!/usr/bin/env python3
"""Scan one commit of a repo with agent_config_audit.py, without checking it out.

    python scan_commit.py <repo> <commit>
    python scan_commit.py <repo> <commit> --json

Copies the commit's files into a new temporary folder, runs the scanner on that folder,
and deletes it. The files are read straight from git's object store (`git ls-tree` and
`git cat-file`), so nothing the repo configures gets to run or to hide a file: no
checkout hooks, no filters, no `export-ignore`. The repo itself is not changed.

Values stay redacted: --show-values is deliberately not offered here. If the commit
cannot be read in full, nothing is scanned. Exit code: the scanner's, or 2 on that error.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCANNER = Path(__file__).resolve().parent / "agent_config_audit.py"
MAX_BLOB = 60_000_000   # the scanner reads no file larger than this
LOCAL_SETTINGS = ".claude/settings.local.json"


class SnapshotError(Exception):
    """The commit could not be copied out in full."""


def git_env() -> dict:
    """Read the objects as committed: no replacement objects, no fetch from a remote."""
    return dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")


def git(repo: str, *args: str) -> bytes:
    """Run a read-only git command and return its stdout."""
    p = subprocess.run(["git", "-C", repo, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env())
    if p.returncode != 0:
        raise SnapshotError(p.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return p.stdout


def safe_parts(path: str) -> list[str] | None:
    """The path split into names, or None when it could land outside the snapshot folder."""
    parts = path.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.lower() == ".git" or "\0" in part:
            return None
        if os.name == "nt" and any(c in part for c in '\\:*?"<>|'):
            return None
    return parts


def add_links(dest: Path, links: list) -> list[str]:
    """Recreate the commit's symlinks, last, so no file is ever written through one. Only links that end
    inside the snapshot are kept: an agent follows them, so the scanner has to see through them too.
    The rest become a plain file holding the target, which the scanner reports for a config folder."""
    notes, top = [], dest.resolve()
    for target, to, _ in links:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(to, target, target_is_directory=(target.parent / os.fsdecode(to)).is_dir())
        except (OSError, ValueError):
            pass   # no right to create links, or the name is taken: written as text below
    for target, to, path in links:
        try:
            inside = target.is_symlink() and top in target.resolve().parents
        except (OSError, RuntimeError):   # a loop
            inside = False
        if inside:
            continue
        try:
            if target.is_symlink():
                target.unlink()
            with open(target, "xb") as fh:
                fh.write(to)
            notes.append(f"link not followed: {path!r}")
        except OSError as e:
            raise SnapshotError(f"cannot write {path!r} here ({type(e).__name__})")
    return notes


def snapshot(repo: str, commit: str, dest: Path) -> list[str]:
    """Write every file of `commit` under `dest`. Returns notes about files left out."""
    notes, links = [], []
    with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env=git_env()) as cat:
        for entry in git(repo, "ls-tree", "-r", "-l", "-z", "--full-tree", commit).split(b"\0"):
            if not entry:
                continue
            meta, raw_path = entry.split(b"\t", 1)
            mode, kind, oid, size = meta.split()
            path = os.fsdecode(raw_path)
            if kind != b"blob":
                continue   # a submodule: its files are not in this repo
            parts = safe_parts(path)
            if parts is None:
                notes.append(f"unsafe path left out: {path!r}")
                continue
            if not size.isdigit():   # git prints BAD when the object is missing or corrupt
                raise SnapshotError(f"cannot read {path!r} from git")
            if int(size) > MAX_BLOB:
                notes.append(f"over {MAX_BLOB // 1_000_000} MB, left out: {path!r}")
                continue
            cat.stdin.write(oid + b"\n")
            cat.stdin.flush()
            header = cat.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise SnapshotError(f"cannot read {path!r} from git")
            data = cat.stdout.read(int(header[2]))
            cat.stdout.read(1)
            target = dest.joinpath(*parts)
            if mode == b"120000":
                links.append((target, data, path))
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                # "x": two names that differ only in case must not silently replace each other.
                with open(target, "xb") as fh:
                    fh.write(data)
            except OSError as e:
                cat.kill()
                raise SnapshotError(f"cannot write {path!r} here ({type(e).__name__}). On a disk that ignores case, "
                                    "names that differ only in case collide; scan it on Linux")
        cat.stdin.close()
    return notes + add_links(dest, links)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Scan one commit's agent config without checking it out.")
    ap.add_argument("repo")
    ap.add_argument("commit")
    ap.add_argument("--json", action="store_true", help="print the scanner's structured JSON")
    a = ap.parse_args(argv)
    try:
        commit = git(a.repo, "rev-parse", "--verify", "--quiet", "--end-of-options",
                     a.commit + "^{commit}").decode().strip()
        with tempfile.TemporaryDirectory(prefix="agent-audit-") as td:
            notes = snapshot(a.repo, commit, Path(td))
            print(f"commit {commit}", file=sys.stderr)
            for note in notes:
                print("!! " + note.encode("ascii", "backslashreplace").decode(), file=sys.stderr)
            if git(a.repo, "ls-tree", "-r", "--name-only", "--full-tree", commit, "--", LOCAL_SETTINGS):
                print(f"!! {LOCAL_SETTINGS} is tracked in this commit", file=sys.stderr)
            cmd = [sys.executable, str(SCANNER), td] + (["--json"] if a.json else [])
            return subprocess.run(cmd).returncode
    except (SnapshotError, OSError) as e:
        print(f"commit not scanned: {e}" if str(e) else f"commit not scanned: no such commit: {a.commit}",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
