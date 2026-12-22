#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.8"
# ///
"""
PreToolUse and PostToolUse hook - the coupling guard.

The problem: some files in every codebase are silently coupled. Edit the API
route without reading the schema and you ship a contract mismatch. Edit the
model without reading the migration and you ship a broken deploy. The agent
cannot know which is which - the coupling lives in your head, or in a rule it
skims past on turn forty.

This hook makes it structural. You declare the coupling once in
`.claude/hooks/dependencies.json`, and the agent cannot edit a file until it has
actually read that file's dependencies in this session.

How it works: the same hook fires after Read and before the edit tools.
  - After Read  -> remember which lines of that file were read this session.
  - Before Edit -> look up what this file depends on. Anything not yet read to
                   the end is either injected as context or blocked, depending
                   on MODE.

Wire it on BOTH events, as settings.json.example does. With only the PreToolUse
entry it still works, but then a Read counts before it is known to have worked.

    MODE = "block"   the edit is refused, the agent is told what to read first
    MODE = "context" the edit proceeds, with the dependency contents injected

"block" is the guarantee and the better demo. "context" is usually the nicer
daily driver: no wasted turn, the contract just arrives at the moment it is
needed. Pick per project.

Fails OPEN: no config, unreadable config, or any error -> allow.

============================================================================
EDIT THESE
============================================================================
"""

MODE = "block"  # "block" | "context"

# Where the coupling map lives, relative to the project root.
CONFIG_PATH = ".claude/hooks/dependencies.json"

# In "context" mode, how much of each dependency to inject.
MAX_INJECT_CHARS = 2000

# ============================================================================

import fnmatch
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

EDIT_TOOLS = ("Edit", "MultiEdit", "Write", "NotebookEdit")
READ_TOOLS = ("Read",)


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


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _record(session_id: str, name: str) -> Path:
    """One small file per session and path, so parallel reads never overwrite each
    other. Under the OS temp dir on purpose, so it never lands in the repo and
    never needs a .gitignore entry."""
    directory = Path(tempfile.gettempdir()) / "claude-hook-deps" / _digest(session_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / name


def _remember(session_id: str, relative: str, tool_input: dict, state: str = "read") -> None:
    """Note the lines a Read covered. No offset and no limit means the whole file."""
    try:
        first = max(int(tool_input.get("offset") or 1), 1)
        last = first + int(tool_input["limit"]) - 1 if tool_input.get("limit") else 0   # 0 = to the end
        with _record(session_id, _digest(relative) + "." + state).open("a", encoding="utf-8") as handle:
            handle.write(f"{first} {last}\n")
    except Exception:
        pass  # forgetting is harmless; it only costs a redundant read


def _was_read(root: Path, session_id: str, relative: str) -> bool:
    """True once the reads recorded for this file cover it from the first line to the last."""
    try:
        after_reads = _record(session_id, "after-reads").exists()
        record = _record(session_id, _digest(relative) + (".read" if after_reads else ".asked"))
        spans = sorted(tuple(map(int, line.split())) for line in record.read_text(encoding="utf-8").splitlines())
    except Exception:
        return False
    if spans and any(first == 1 and last == 0 for first, last in spans):
        return True
    try:
        total = len((root / relative).read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return False
    covered = 0
    for first, last in spans:
        if first > covered + 1:
            break
        covered = max(covered, last or total)
    return covered >= total


def _relative(root: Path, raw: str) -> str:
    """Project-relative, forward-slashed, so config globs are portable."""
    try:
        path = Path(raw)
        if not path.is_absolute():
            path = root / path
        return path.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        return str(raw).replace("\\", "/")


def _load_config(root: Path) -> dict:
    try:
        raw = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
        # Accept either {"globs": {...}} or a bare mapping.
        return raw.get("globs", raw) if isinstance(raw, dict) else {}
    except Exception:
        return {}


def required_for(config: dict, relative: str) -> list:
    """Every declared dependency whose glob matches this file, de-duplicated."""
    required = []
    for pattern, deps in config.items():
        if not isinstance(deps, list):
            continue
        if fnmatch.fnmatch(relative, pattern):
            for dep in deps:
                if dep not in required and dep != relative:
                    required.append(dep)
    return required


def main() -> None:
    try:
        data = json.load(sys.stdin)
        tool_name = data.get("tool_name", "")
        tool_input = data.get("tool_input", {}) or {}
        session_id = data.get("session_id", "") or "unknown"
        raw_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if not raw_path:
            sys.exit(0)

        # The file says which checkout this is about: the project, or a worktree of it.
        project = os.environ.get("CLAUDE_PROJECT_DIR", "").strip()
        root = _project_root(os.path.dirname(raw_path) if project and os.path.isabs(raw_path) else data.get("cwd"))
        project = Path(project or root)
        if root != project:
            session_id += f" {root}"   # a Read of the project's copy is not a Read of this one
        relative = _relative(root, raw_path)

        # PostToolUse only fires for a Read that worked, so it is the one that counts.
        # The PreToolUse note is used only where the PostToolUse entry is not wired.
        if tool_name in READ_TOOLS:
            after = data.get("hook_event_name") == "PostToolUse"
            if after:
                _record(session_id, "after-reads").touch()
            _remember(session_id, relative, tool_input, "read" if after else "asked")
            sys.exit(0)

        if data.get("hook_event_name") == "PostToolUse":
            sys.exit(0)

        if tool_name not in EDIT_TOOLS:
            sys.exit(0)

        config = _load_config(root) or _load_config(project)
        if not config:
            sys.exit(0)  # nothing declared, nothing to enforce

        missing = [dep for dep in required_for(config, relative) if not _was_read(root, session_id, dep)]
        if not missing:
            sys.exit(0)

        # Only enforce dependencies that actually exist on disk. A stale entry in
        # the config should not be able to deadlock an edit.
        missing = [dep for dep in missing if (root / dep).is_file()]
        if not missing:
            sys.exit(0)

        if MODE == "context":
            blocks = []
            for dep in missing:
                body = (root / dep).read_text(encoding="utf-8", errors="replace")
                if len(body) > MAX_INJECT_CHARS:
                    body = body[:MAX_INJECT_CHARS] + "\n... [truncated]"
                blocks.append(f"--- {dep} ---\n{body}")
                for state in ("read", "asked"):
                    _remember(session_id, dep, {}, state)  # injected counts as delivered

            print(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": (
                        f"`{relative}` is coupled to the following file(s). "
                        "Their current contents:\n\n" + "\n\n".join(blocks)
                    ),
                }
            }))
            sys.exit(0)

        # MODE == "block"
        listing = "\n".join(f"  - {dep}" for dep in missing)
        print(
            f"BLOCKED: `{relative}` is coupled to file(s) you have not read in full this session.\n"
            f"{listing}\n\n"
            "Read them first, then make this edit. They define the contract this "
            "file has to satisfy, and editing blind is how the two drift apart.",
            file=sys.stderr,
        )
        sys.exit(2)

    except Exception:
        sys.exit(0)


if __name__ == "__main__":
    main()
