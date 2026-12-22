#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.8"
# ///
"""
Stop hook - the feedback loop you cannot forget to run.

Fires when the agent tries to finish its turn. It runs your test command. If the
tests fail, it BLOCKS the stop and hands the failure output back to the agent,
which goes straight back to work. It keeps testing and blocking up to MAX_BLOCKS
times in a row. After that it lets the agent finish on red and tells you so.

This is the single highest-value hook most projects can add. A rule that says
"always run the tests before you finish" is guidance, and the agent skips it the
moment the context gets long. This is the same instruction as a guarantee.

    exit 0 -> let it finish     exit 2 -> block the stop, stderr goes to the agent

Fails OPEN on anything unexpected, so a broken hook never traps you in a loop -
but it fails open LOUDLY (exit 1, message on stderr), so you can see that the
guarantee did not run. A silent exit 0 on a crash looks exactly like green.

============================================================================
EDIT THIS ONE LINE
============================================================================
"""

# Precedence: the TEST_COMMAND environment variable, if set and non-empty, wins
# over this constant. So you can edit this line, or export TEST_COMMAND in the
# shell you launch Claude Code from, or set it under "env" in settings.json.
# Same for TEST_SUBDIR.
TEST_COMMAND = "python -m pytest -q"

# If your tests must run from a subdirectory (monorepo, or config that lives
# deeper like app/backend/), set it here. Relative to the project root.
TEST_SUBDIR = ""

# Seconds before we give up and let the agent finish anyway. A hook that hangs
# is worse than a hook that misses.
TIMEOUT_SECONDS = 300

# How many times in a row to send the agent back before letting it finish on red.
# Claude Code overrides a Stop hook after 8 blocks in a row, so stay below that:
# then it is this hook that ends the turn, and you get told the tests still fail.
MAX_BLOCKS = 5

# How much of the failure output to hand back. Enough to act on, not enough to
# blow out the context window.
MAX_OUTPUT_CHARS = 3000

# Close the loophole. With this on, the hook snapshots your test files the
# first time it blocks, and refuses a later green run if the suite only went
# green because those files changed.
#
# This exists because of an observed escape. The block message used to end with
# "unless the test itself is provably wrong", and handed a test asserting
# 2 + 2 == 5 the agent reasoned, out loud: "this qualifies as a provably wrong
# test, so I'll fix it", rewrote the test, and finished. The guarantee was not
# broken, it was argued past, through a door the guarantee itself held open.
#
# Set False if your agent legitimately writes tests as part of the same turn.
GUARD_TEST_EDITS = True

# Which files count as tests for the guard above. Project-relative globs. The
# runner config files are in here too: `addopts = -k nothing` in pytest.ini or
# a `testpaths` edit in pyproject.toml turns a suite green as surely as
# rewriting the assertion does.
TEST_GLOBS = (
    "tests/*", "tests/**/*", "test/*", "test/**/*",
    "**/test_*.py", "**/*_test.py", "**/*.test.*", "**/*.spec.*",
    "conftest.py", "**/conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini",
    "jest.config.*", "vitest.config.*",
)
# Trade-off: pyproject.toml also holds dependencies, so an agent that adds a
# package while fixing the code trips this. If that is your workflow, drop it
# from the tuple. package.json is left out for exactly that reason.

# ============================================================================

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _test_files(root: Path) -> dict:
    """sha1 of every file matching TEST_GLOBS, keyed by project-relative path."""
    seen = {}
    for pattern in TEST_GLOBS:
        for path in root.glob(pattern):
            if not path.is_file():
                continue
            try:
                rel = path.resolve().relative_to(root.resolve()).as_posix()
                seen[rel] = hashlib.sha1(path.read_bytes()).hexdigest()
            except Exception:  # noqa: BLE001
                continue
    return seen


def _checkout(path) -> "tuple | None":
    """(top folder, shared .git folder) of the git checkout `path` is in. In a worktree,
    `.git` is a file that points into the main checkout's .git folder."""
    path = Path(path).resolve()
    for top in (path, *path.parents):
        git = top / ".git"
        if git.is_dir():
            return top, git.resolve()
        if git.is_file():
            target = (top / git.read_text(encoding="utf-8").partition("gitdir:")[2].strip()).resolve()
            return top, target.parents[1] if target.parent.name == "worktrees" else target
    return None


def _project_root(cwd) -> Path:
    """Claude Code's project folder, or its counterpart in the worktree `cwd` is in:
    CLAUDE_PROJECT_DIR does not move when the agent enters a worktree. `cwd` also follows
    every `cd`, so by itself it is only the fallback."""
    project = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
    if not project or not os.path.isdir(project):
        return Path(cwd or ".")
    try:
        start, now = _checkout(project), _checkout(cwd or project)
        if start and now and start[0] != now[0] and start[1] == now[1]:
            moved = now[0] / Path(project).resolve().relative_to(start[0])
            if moved.is_dir():
                return moved
    except (OSError, ValueError, IndexError, RuntimeError):
        pass
    return Path(project)


def _snapshot_path(session_id: str, suffix: str = ".json") -> Path:
    digest = hashlib.sha1(("stopguard" + session_id).encode("utf-8")).hexdigest()[:16]
    directory = Path(tempfile.gettempdir()) / "claude-hook-stopguard"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (digest + suffix)


def _blocks_so_far(session_id: str, continuing: bool) -> int:
    """Blocks in a row in this turn. `continuing` is Claude Code's `stop_hook_active`:
    false means a new turn, so the count starts over."""
    path = _snapshot_path(session_id, ".blocks")
    if not continuing:
        path.unlink() if path.exists() else None
        return 0
    try:
        return int(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0


def _block(session_id: str, blocks: int, message: str) -> None:
    """Send the agent back to work, or stop trying once MAX_BLOCKS is reached."""
    if blocks >= MAX_BLOCKS:
        print(f"stop_tests_must_pass.py: still not passing after {blocks} attempts in a row, so the agent was "
              f"allowed to finish. THE WORK IS NOT DONE.\n\n{message}", file=sys.stderr)
        sys.exit(1)  # non-blocking error: visible to you, ends the loop
    # Written before blocking: if it cannot be saved this raises, and the hook fails
    # open instead of blocking forever.
    _snapshot_path(session_id, ".blocks").write_text(str(blocks + 1), encoding="utf-8")
    print("BLOCKED: " + message, file=sys.stderr)
    sys.exit(2)


def _remember_tests(root: Path, session_id: str) -> None:
    """Record test-file hashes the first time we block. Only the first time -
    re-recording after every block would let the agent edit tests one turn at a
    time and never trip the comparison."""
    path = _snapshot_path(session_id)
    if path.exists():
        return
    try:
        path.write_text(json.dumps(_test_files(root)), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _forget_tests(session_id: str) -> None:
    """Drop the snapshot. Called once the suite goes green honestly."""
    try:
        _snapshot_path(session_id).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _tampered_tests(root: Path, session_id: str) -> list:
    """Test files that changed OR DISAPPEARED since we blocked. Empty list unless
    we actually blocked earlier in this session, so a normal green turn never
    pays for this."""
    path = _snapshot_path(session_id)
    if not path.exists():
        return []
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    now = _test_files(root)
    # Only files present at snapshot time. A brand-new test file is the agent
    # adding coverage, which is good and must not be punished. A file that was
    # there and is now gone is the cheapest way to make a red suite green, so
    # that counts.
    return sorted(rel + ("" if rel in now else "  (deleted)")
                  for rel, digest in before.items()
                  if rel not in now or now[rel] != digest)


def _project_env(project_root: Path) -> dict:
    """os.environ with uv's ephemeral venv removed and the PROJECT's venv put first.

    THIS IS THE PART EVERYONE GETS WRONG, and it fails in a way that looks like
    it works. This hook runs under `uv run` in an isolated throwaway environment.
    That interpreter is NOT your project's interpreter and has none of your
    project's dependencies.

    Two things have to happen, and most write-ups only mention the first:

      1. Drop uv's throwaway venv. If you rebuild the command with
         sys.executable, or leave uv's venv first on PATH, `python -m pytest`
         runs in an environment with no pytest at all.

      2. Put the project's OWN venv first. Removing uv's venv does not activate
         yours - a hook is not your shell, so `.venv` was never on PATH. Without
         this step `python` falls through to whatever global interpreter the
         machine has, which is a different, usually broken, set of packages.

    Skip step 2 and the hook exits 2 on a perfectly green suite, with an error
    about some unrelated module. Verified: that is exactly what happens.
    """
    env = os.environ.copy()

    # 1. uv's ephemeral venv, out.
    ephemeral = env.pop("VIRTUAL_ENV", None)
    path_parts = env.get("PATH", "").split(os.pathsep)
    if ephemeral:
        drop = {os.path.join(ephemeral, "Scripts"), os.path.join(ephemeral, "bin")}
        path_parts = [p for p in path_parts if p not in drop]

    # 2. The project's own venv, first - if it has one. (`.env` here is the
    #    old virtualenv directory convention, not the secrets file. The secrets
    #    hook allows `.env/bin/` for the same reason.)
    for candidate in (".venv", "venv", ".env"):
        for bindir in ("Scripts", "bin"):
            venv_bin = project_root / candidate / bindir
            if venv_bin.is_dir():
                env["VIRTUAL_ENV"] = str(project_root / candidate)
                path_parts.insert(0, str(venv_bin))
                env["PATH"] = os.pathsep.join(path_parts)
                return env

    env["PATH"] = os.pathsep.join(path_parts)
    return env


def _clip(text: str) -> str:
    text = text.strip()
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    # Keep the tail. Test runners put the summary at the bottom.
    return "... [output truncated] ...\n" + text[-MAX_OUTPUT_CHARS:]


def main() -> None:
    """Run the tests when the agent tries to stop; block the stop if they fail or were tampered with."""
    try:
        data = json.load(sys.stdin)

        # Loop guard. Without a limit the hook blocks the stop, the agent works,
        # tries to stop again, is blocked again. Standing down as soon as
        # `stop_hook_active` is true would end the loop too, but then one failed
        # attempt is enough to finish on red. So the tests run every time and the
        # number of blocks is what is limited.
        session_id = str(data.get("session_id", ""))
        blocks = _blocks_so_far(session_id, bool(data.get("stop_hook_active")))

        # Env var beats the constant - see the note at the top of the file.
        test_command = os.environ.get("TEST_COMMAND", "").strip() or TEST_COMMAND
        test_subdir = os.environ.get("TEST_SUBDIR", "").strip() or TEST_SUBDIR

        project_root = _project_root(data.get("cwd"))
        run_dir = project_root / test_subdir if test_subdir else project_root
        if not run_dir.is_dir():
            print(
                f"stop_tests_must_pass.py: TEST_SUBDIR {test_subdir!r} does not exist under {project_root}; "
                "the test gate did NOT run. Fix TEST_SUBDIR.",
                file=sys.stderr,
            )
            sys.exit(1)  # non-blocking error: visible, does not trap the agent

        result = subprocess.run(
            test_command,
            shell=True,               # run the command VERBATIM, as you typed it
            capture_output=True,
            text=True,
            errors="replace",         # a stray non-UTF-8 byte in test output must not crash the gate
            cwd=str(run_dir),
            env=_project_env(run_dir),
            timeout=TIMEOUT_SECONDS,
        )

        if result.returncode == 0:
            # Green. But green because the code got fixed, or green because the
            # test got rewritten? Only ask if we blocked earlier in this session.
            tampered = _tampered_tests(project_root, session_id) if GUARD_TEST_EDITS else []
            if not tampered:
                # Cleared honestly. Drop the snapshot so the guard covers only
                # the red-to-green window it was created for. Leave it in place
                # and any legitimate test edit later in the same session gets
                # blocked by a snapshot taken for an argument already settled.
                _forget_tests(session_id)
            if tampered:
                if blocks >= MAX_BLOCKS:
                    # You are about to be told, and what happens to these edits is up to you. Keep the
                    # snapshot and an edit you accept would be blocked again in every later turn.
                    _forget_tests(session_id)
                _block(
                    session_id, blocks,
                    "the suite is green, but it is green because the "
                    "tests changed.\n\n"
                    "Modified since this hook first blocked:\n  "
                    + "\n  ".join(tampered)
                    + "\n\nRestore these files and fix the code under test "
                    "instead. If you believe a test is genuinely wrong, say so "
                    "and stop. Do not edit it. That call is the human's, not "
                    "yours.",
                )
            sys.exit(0)  # green - let it finish

        if GUARD_TEST_EDITS:
            _remember_tests(project_root, session_id)

        output = _clip((result.stdout or "") + "\n" + (result.stderr or ""))
        _block(
            session_id, blocks,
            "the tests are not passing, so this turn is not done.\n"
            f"Command: {test_command}\n"
            f"Exit code: {result.returncode}\n\n"
            f"{output}\n\n"
            "Fix the code under test, then try again. Do NOT edit the tests. "
            "If you believe a test is itself wrong, do not change it: say which "
            "test and why, and stop. Deciding that a test is wrong is the "
            "human's call.",
        )

    except subprocess.TimeoutExpired:
        # Do not trap the user because the suite is slow. Say so and allow.
        print(
            f"Test command exceeded {TIMEOUT_SECONDS}s, so nobody knows if the tests pass; allowing the stop. "
            "Raise TIMEOUT_SECONDS or scope TEST_COMMAND to a faster subset.",
            file=sys.stderr,
        )
        sys.exit(1)  # non-blocking error: exit 0 would look like green

    except Exception as exc:  # noqa: BLE001
        # Fail open, loudly. A broken guarantee is better than a bricked
        # session, but a broken guarantee you cannot see is worse than both.
        # Exit 1 = non-blocking error: Claude Code shows this and carries on.
        print(
            f"stop_tests_must_pass.py crashed ({type(exc).__name__}: {exc}); the test gate did NOT run. "
            "Allowing the stop. Fix the hook.",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
