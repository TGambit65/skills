"""Protected paths, size cap, and the binary-asset ban. Structural, not prompted.

FACTORY_RULES.md 5, 6 and 8. This runs BEFORE any other evaluation, because a change
that can edit the rulebook must not be judged against the edited rulebook.

Usage:
    python factory/guard.py [--base <ref>] [--head <ref>]

Defaults to comparing the working tree against the base branch. Exits:
    0  PROTECTED_OK
    1  PROTECTED_VIOLATION   a protected file was touched -- auto-reject, no fix attempt
    2  GUARD_ERROR           the guard could not run, which is NOT a pass

Exit code 2 matters more than it looks. A guard that cannot determine the diff must fail
closed. Failing open here would mean "we could not check, so we merged", which is the
same class of mistake as counting a skipped check as a passed one.
"""
from __future__ import annotations
import fnmatch
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Kept here, in code, rather than in a data file the factory could plausibly be asked to
# edit as part of some other task. factory/** is itself protected, so this list is
# protected by the rule it defines.
PROTECTED = [
    # Governance -- the constitution. The agent cannot amend the rules it is judged by.
    "MISSION.md", "FACTORY_RULES.md", "CLAUDE.md", "AGENTS.md", "FACTORY.md",
    # The PRD the mission was compressed from. ADD YOUR PATH.
    "docs/*.prd.md",
    # The locks: thresholds a human chose, and the ratchet floor. Protected so that
    # raising a floor is a deliberate human commit rather than something a builder can
    # do in the same PR that made the floor inconvenient.
    ".factory/locks/*",
    # The holdout: the assertions the builder does not get to weaken.
    ".factory/holdout/*",
    # The gate's record of which commit it approved. Never part of a branch.
    ".factory/validated/*",
    # The machinery, including this file. factory/* being on its own list is what stops
    # a PR supplying the guard that judges it.
    "factory/*",
    # The validation harness, all of it: the gate script, the end-to-end path and the
    # deliberate-defect set. A builder that can edit its own judge can make any claim true.
    # New coverage goes in the project's own tests; a harness change is a human commit.
    # CHANGE THE PATH if FACTORY_VALIDATE_CMD points somewhere else.
    "harness/*",
    # Secrets. Being unable to EDIT one does not stop `git add -A` from publishing one
    # that appears for the first time - see the pre-flight in run-workflow.sh.
    ".env", ".env.*", "*.local", "*credential*", "*secret*",
]

# ADD ANYTHING WITH A BLAST RADIUS YOU CANNOT ABSORB. Auth modules, rate-limit
# constants, payment code, migrations, CI config, Dockerfiles, deploy/ and infra/.
# The interview's R3 (the defaults table) exists to produce this list; seed it, do not just accept
# whatever came back.
PROTECTED += [
    # ".github/*",
    # "deploy/*", "infra/*",
    # "Dockerfile", "docker-compose*.yml",
    # "app/auth/*",
]

# Optional: a whole file category banned by extension rather than by intent, for the
# case where a mission says "no imported assets" or "no vendored binaries". Checked by
# extension because "just one placeholder" is how the exception becomes the rule.
# Leave empty if this does not apply to your project.
BINARY_ASSETS: list[str] = [
    # "*.png", "*.jpg", "*.gif", "*.wav", "*.mp3", "*.ttf",
]

# Crude, and it works. Unsupervised agents ship 3,000-line PRs nobody can review, and
# "nobody can review it" is where a factory stops being auditable even in principle.
SIZE_CAP = int(os.environ.get("FACTORY_SIZE_CAP", "500"))
SIZE_EXEMPT = [".factory/runs/*", ".factory/locks/*"]

# THE SCOPE LEASH, and it is a file count rather than a line count on purpose.
#
# The failure it catches is specific and it is not size: a cleanup or refactor node with
# no scope will grow a six-file PR into eleven, and introduce a bug in one of the five it
# was never asked to touch. That PR can be well under the line cap the whole way - five
# one-line "while I was in here" edits cost nothing in lines and are exactly the diff no
# reviewer would have approved.
#
# A cap enforced in code beats the same instruction in a prompt, which is a suggestion
# with good manners. Raise it deliberately for a repo whose changes genuinely span more
# files; set it to 0 to disable and accept that the line cap is your only scope control.
FILE_CAP = int(os.environ.get("FACTORY_FILE_CAP", "12"))


def git(*args: str) -> tuple[int, str]:
    p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return p.returncode, p.stdout.strip()


def git_z(*args: str) -> tuple[int, list[str]]:
    """Run a git command that was given `-z` and split its output on NUL.

    NUL-separated because it is the only form in which git prints a path exactly as it is.
    Without it, a name holding a space, a quote or a non-ASCII letter arrives quoted and
    matches no pattern below.
    """
    p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    out = p.stdout.decode("utf-8", "surrogateescape")
    return p.returncode, [part for part in out.split("\0") if part]


def diff_stat(rng: str) -> tuple[int, dict[str, int]]:
    """{path: lines changed}, with a renamed file counted once, under its new name.

    Rename detection is right HERE and wrong in the protected check: a renamed file is one
    file of work, but both of its paths were touched.
    """
    p = subprocess.run(["git", "diff", "--numstat", "-M", "-z", rng], cwd=ROOT,
                       capture_output=True)
    fields = p.stdout.decode("utf-8", "surrogateescape").split("\0")
    out: dict[str, int] = {}
    i = 0
    while i < len(fields):
        parts = fields[i].split("\t", 2)   # a name can hold a tab
        i += 1
        if len(parts) != 3:
            continue
        added, removed, path = parts
        if not path:                                # a rename: old and new names follow
            path = fields[i + 1]
            i += 2
        out[path] = (int(added) + int(removed)) if added.isdigit() and removed.isdigit() else 0
    return p.returncode, out


def base_ref(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    for cand in ("origin/HEAD", "main", "master"):
        rc, out = git("rev-parse", "--verify", "--quiet", cand)
        if rc == 0 and out:
            return cand
    return None


def matches(path: str, patterns: list[str]) -> bool:
    # Lowercased on both sides: on a case-insensitive disk (macOS, Windows) `Factory/x`
    # and `factory/x` are the same file.
    p = path.replace("\\", "/").lower()
    return any(fnmatch.fnmatch(p, pat.lower())
               or fnmatch.fnmatch(p.rsplit("/", 1)[-1], pat.lower())
               for pat in patterns)


def main() -> int:
    argv = sys.argv[1:]
    base = base_ref(argv[argv.index("--base") + 1] if "--base" in argv else None)
    head = argv[argv.index("--head") + 1] if "--head" in argv else None

    if base is None:
        print("GUARD_ERROR: no base branch found. The guard fails closed: a diff that "
              "cannot be computed is not a diff that was checked.")
        return 2

    # THREE dots, always. `git diff main` compares the two TIPS, so a branch cut before
    # main moved reports main's later commits as though this branch had made them -- and
    # main's later commits routinely touch factory/** and the locks. Every such branch was
    # auto-rejected under 6.1 for protected files it never went near: a false positive in
    # the most severe gate there is, firing more often the longer a branch lives.
    #
    # `main...HEAD` compares against the MERGE BASE: what this branch actually changed.
    rng = f"{base}...{head}" if head else f"{base}...HEAD"

    # `--no-renames`: every path that was touched, a moved file's old one included.
    rc, changed = git_z("diff", "--name-only", "--no-renames", "-z", rng)
    if rc != 0:
        print(f"GUARD_ERROR: git diff {rng} failed. Failing closed.")
        return 2
    rc, stat = diff_stat(rng)
    if rc != 0:
        print(f"GUARD_ERROR: git diff --numstat {rng} failed. Failing closed.")
        return 2
    scoped = list(stat)

    # A three-dot diff only sees COMMITTED work. In the workflow the guard runs after the
    # commit step so that is the whole story, but anything run by hand on a dirty tree
    # would otherwise be checked against nothing and print a confident PROTECTED_OK. The
    # union costs nothing and keeps the guard failing closed rather than blind.
    if not head:
        # `-uall`, and it is not optional. The default (`-unormal`) collapses an untracked
        # DIRECTORY into a single entry - `src/` rather than the forty files inside it. So
        # a node that creates a whole new directory reported one changed file, sailed past
        # any file-count scope cap, and had none of its contents checked against the
        # protected list or the banned categories individually. Found by pointing the new
        # scope leash at thirteen new files in a new folder and watching it report one.
        rc, dirty = git_z("status", "--porcelain", "-z", "--no-renames",
                          "--untracked-files=all")
        if rc != 0:
            print("GUARD_ERROR: git status failed. Failing closed.")
            return 2
        for row in dirty:
            path = row[3:]                          # two status columns, a space, the path
            if path not in changed:
                changed.append(path)
            if path not in scoped:
                scoped.append(path)

    lines = sum(n for path, n in stat.items() if not matches(path, SIZE_EXEMPT))

    print(f"GUARD_START range={rng} files={len(changed)} lines={lines}")

    violations: list[tuple[str, str]] = []
    for f in changed:
        if matches(f, PROTECTED):
            violations.append((f, "protected file (FACTORY_RULES.md 5)"))
        elif matches(f, BINARY_ASSETS):
            violations.append((f, "banned file category (see BINARY_ASSETS)"))

    for f in changed:
        print(f"  {'BLOCK' if any(v[0] == f for v in violations) else 'ok   '}  {f}")

    print(f"GUARD_FILES_CHECKED={len(changed)}")

    if violations:
        print(f"PROTECTED_VIOLATION={len(violations)}")
        for f, why in violations:
            print(f"  {f}: {why}")
        print("Auto-reject, no fix attempt (FACTORY_RULES.md 6). Needing one of these "
              "touched means the scope was misunderstood, which is a triage bug rather "
              "than a code bug -- escalate to needs-human.")
        return 1

    scoped = [f for f in scoped if not matches(f, SIZE_EXEMPT)]
    if FILE_CAP and len(scoped) > FILE_CAP:
        print(f"SCOPE_VIOLATION: {len(scoped)} files changed, cap is {FILE_CAP}. "
              "A node that can edit outside its own scope will grow the PR and introduce "
              "a bug in a file nobody asked it to touch. Split the work into a sub-issue.")
        return 1

    if lines > SIZE_CAP:
        print(f"SIZE_VIOLATION: {lines} lines changed, cap is {SIZE_CAP} "
              "(FACTORY_RULES.md 8). Split the work into a sub-issue rather than "
              "shipping something nobody could review even in principle.")
        return 1

    print("PROTECTED_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
