#!/usr/bin/env python3
"""Run the ablation experiment. The agent calls this; the user watches.

Executes the same probe task N times with the AI layer intact and N times with it
stripped, in throwaway git worktrees, and collects the resulting diffs for grading.

Two properties make this safe to run unattended:

  * Your working tree is never modified. Every run happens in a detached worktree
    created from HEAD in a temp directory and deleted afterwards. Nothing is moved
    aside, so there is no restore step that can fail and leave you stripped.
  * Worktrees live OUTSIDE the repo. An agent started inside the repo would walk
    up and find the very CLAUDE.md this script just removed.

Why N runs per arm rather than one: agent runs are nondeterministic. A single
control-vs-stripped pair is a point estimate, and two runs of the SAME arm can
differ more than the two arms differ. Only a rule that behaves consistently across
runs is evidence of anything.

What this script writes, and where:
  * `<repo>/.ablation/<timestamp>/` (or --out): diffs, summary.json, task.md. The
    directory carries its own `.gitignore` containing `*`, so nothing tracked in
    the user's repo is edited and `git status` stays clean.
  * Temporary worktrees under the system temp dir, removed in a `finally` block
    whether the run succeeded, failed, or timed out (unless --keep-worktrees).
  * Diffs are taken against the commit the worktree started from, so work the agent
    committed is still in them. Layer files are left out of the diff in BOTH arms:
    "deleted CLAUDE.md" would identify the arm and defeat blind grading.

The default agent command is
    claude -p --output-format json --permission-mode acceptEdits [--model M]
with the prompt on stdin. Those flags exist in Claude Code's documented CLI at
the time of writing; verify against your installed version with `claude --help`.
Note `acceptEdits` auto-approves file edits but NOT arbitrary shell commands, so a
probe task that must run tests or a build needs e.g.
    --claude-arg=--allowedTools --claude-arg=Bash
or a --runner of your own. --dry-run prints the exact command.

Usage:
  python run_ablation.py <repo> --task-file task.md
  python run_ablation.py <repo> --task-file task.md --runs 3 --scope all
  python run_ablation.py <repo> --task-file task.md --dry-run

requires-python: >=3.8. Zero dependencies beyond git and the agent CLI.
Exit codes: 0 = both arms produced usable runs; 1 = nothing to ablate, or at
least one arm produced nothing usable (do not grade); 2 = bad arguments (not a
git repo, missing or empty task file, --runs < 1, agent CLI not found).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from map_layer import ALWAYS, ONDEMAND, iter_matches  # noqa: E402

CONTROL, STRIPPED = "control", "stripped"


# ---------------------------------------------------------------- git plumbing

def git(args: list[str], cwd: Path, check: bool = True) -> str:
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout


def repo_root(start: Path) -> Path:
    out = git(["rev-parse", "--show-toplevel"], start).strip()
    return Path(out).resolve()


def head_sha(root: Path) -> str:
    return git(["rev-parse", "HEAD"], root).strip()


def is_dirty(root: Path) -> bool:
    return bool(git(["status", "--porcelain"], root).strip())


# ---------------------------------------------------------------- the layer

def layer_targets(root: Path, scope: str) -> list[dict]:
    """The artifacts the stripped arm removes. Enforcement is never touched:
    hooks and permissions run as code and spend no attention budget, so removing
    them would change mechanics rather than the variable under test.

    Instruction files in subfolders go in both scopes: they load as soon as the agent
    works in that folder. A file that is only there because a rules file imports it
    stays. Nothing pulls it in once the rules file is gone, and it is often a README or
    a config the task needs."""
    kinds = {ALWAYS} if scope == "always" else {ALWAYS, ONDEMAND}
    return [i for i in iter_matches(root)
            if (i["kind"] in kinds or i.get("nested")) and not i.get("imported")]


SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".rb",
                   ".java", ".kt", ".cs", ".php", ".swift", ".toml", ".json"}
SKIP = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__",
        ".next", "target", ".ablation"}


def build_dependencies(root: Path, targets: list[dict]) -> list[str]:
    """Does the repo's own source read its AI layer? A CLI that imports its skill
    markdown at build time breaks the moment those files go missing, and the user
    reads a compile error as an agent regression."""
    names = {Path(t["path"]).name for t in targets}
    names |= {t["path"] for t in targets}
    hits = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix not in SOURCE_SUFFIXES:
            continue
        # Relative parts: an absolute path through a folder named `build` would
        # otherwise skip the entire repo.
        if any(part in SKIP for part in p.relative_to(root).parts):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for n in names:
            if n in text:
                hits.append(f"{p.relative_to(root).as_posix()} references {n}")
                break
    return hits


# ---------------------------------------------------------------- one run

def build_command(model: str | None, runner: str | None,
                  claude_args: list[str]) -> tuple[list[str] | str, bool]:
    """Returns (command, use_shell). The prompt always arrives on stdin, never in
    argv: Windows caps a command line at 32,767 chars and a real probe task plus
    its context blows through that as a misleading 'file not found'.

    Flags below match Claude Code's documented CLI (`-p`, `--output-format json`,
    `--permission-mode acceptEdits`, `--model`). Verify against your installed
    version with `claude --help`; the CLI changes."""
    if runner:
        return runner, True
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError(
            "`claude` is not on PATH. Install Claude Code, or pass --runner with the "
            "headless command for your agent (it must read the prompt on stdin).")
    cmd = [exe, "-p", "--output-format", "json", "--permission-mode", "acceptEdits"]
    if model:
        cmd += ["--model", model]
    cmd += claude_args
    return cmd, False


def run_one(root: Path, sha: str, arm: str, index: int, prompt: str,
            targets: list[dict], cmd, use_shell: bool,
            timeout: int, keep: bool) -> dict:
    """One worktree, one agent session, one diff. Fresh worktree per run so runs
    never compound on each other. Cleanup is in `finally`: a crash, a timeout or
    an agent error still removes the worktree (unless --keep-worktrees)."""
    tmp = Path(tempfile.mkdtemp(prefix=f"ablate-{arm}-{index}-"))
    wt = tmp / "repo"
    rec: dict = {"arm": arm, "index": index, "removed": [], "ok": False}
    started = time.time()
    try:
        git(["worktree", "add", "--detach", "--quiet", str(wt), sha], root)

        if arm == STRIPPED:
            for t in targets:
                f = wt / t["path"]
                if f.exists():
                    f.unlink()
                    rec["removed"].append(t["path"])
            # Drop directories left empty, so nothing looks half-present.
            for t in sorted({str(Path(t["path"]).parent) for t in targets}, reverse=True):
                d = wt / t
                try:
                    if d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                except OSError:
                    pass

        proc = subprocess.run(
            cmd, cwd=str(wt), input=prompt, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, shell=use_shell)

        rec["exit_code"] = proc.returncode
        rec["stderr_tail"] = (proc.stderr or "")[-600:]
        try:
            payload = json.loads(proc.stdout)
            # A runner can print valid JSON without is_error and still exit nonzero;
            # either signal makes the run a failure, kept out of grading.
            rec["agent_error"] = bool(payload.get("is_error")) or proc.returncode != 0
            rec["result_text"] = str(payload.get("result", ""))[:4000]
            rec["cost_usd"] = payload.get("total_cost_usd")
            rec["num_turns"] = payload.get("num_turns")
            usage = payload.get("usage") or {}
            rec["output_tokens"] = usage.get("output_tokens")
        except (json.JSONDecodeError, TypeError):
            # A non-Claude runner may print plain text. Not fatal: the diff is
            # the measurement, the transcript is only context for grading.
            rec["result_text"] = (proc.stdout or "")[:4000]
            rec["agent_error"] = proc.returncode != 0

        # Layer files are left out of the diff below. An agent that RECREATED a
        # stripped one (writing its own CLAUDE.md is a plausible move with none
        # present) also spent part of its run on it, so the run is no longer a clean
        # measurement. Keep that content as a separate result and don't grade the run.
        recreated = [r for r in rec["removed"] if (wt / r).exists()]
        if recreated:
            rec["recreated"] = {r: (wt / r).read_text(encoding="utf-8", errors="replace")[:20000]
                                for r in recreated}
            rec["note"] = ("agent recreated stripped instruction file(s): "
                           f"{', '.join(recreated)}; run kept out of grading (content in 'recreated')")

        # Against the base COMMIT, not HEAD: an agent that commits its own work moves
        # HEAD, and a diff against it is empty. The same files are left out in both arms.
        # A git error here raises: an empty diff must mean that nothing changed.
        git(["add", "-A"], wt)
        against = ["--cached", "--no-ext-diff", sha, "--", ".",
                   *(f":(top,exclude,literal){t['path']}" for t in targets)]
        rec["diff"] = git(["diff", *against], wt)
        rec["files_changed"] = [
            l for l in git(["diff", "--name-only", *against], wt).splitlines() if l]
        rec["ok"] = not rec.get("agent_error") and bool(rec["diff"].strip()) and not recreated
        if not rec["diff"].strip() and not recreated:
            rec["note"] = "agent produced no file changes"
    except subprocess.TimeoutExpired:
        rec["note"] = f"timed out after {timeout}s"
    except Exception as exc:  # a broken run must not sink the other five
        rec["note"] = f"{type(exc).__name__}: {exc}"
    finally:
        rec["duration_s"] = round(time.time() - started, 1)
        if keep:
            rec["worktree_kept"] = str(wt)
        else:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)],
                           cwd=str(root), capture_output=True, text=True)
            shutil.rmtree(tmp, ignore_errors=True)
            subprocess.run(["git", "worktree", "prune"], cwd=str(root),
                           capture_output=True, text=True)
    return rec


# ---------------------------------------------------------------- main

def main() -> int:
    """Parse arguments, run both arms of the ablation in parallel worktrees, and write the results."""
    ap = argparse.ArgumentParser(
        description="Run the control and stripped arms of an AI-layer ablation.")
    ap.add_argument("repo", nargs="?", default=".")
    ap.add_argument("--task-file", required=True,
                    help="file holding the probe-task prompt, reused verbatim by every run")
    ap.add_argument("--runs", type=int, default=2, help="runs PER ARM (default 2)")
    ap.add_argument("--scope", choices=["always", "all"], default="always")
    ap.add_argument("--model", default=None)
    ap.add_argument("--jobs", type=int, default=2, help="concurrent runs (default 2)")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds per run")
    ap.add_argument("--runner", default=None,
                    help="shell command for a non-Claude agent; must read the prompt on stdin")
    ap.add_argument("--claude-arg", action="append", default=[], metavar="ARG",
                    help="extra argument appended to the claude command (repeatable; use "
                         "--claude-arg=--allowedTools --claude-arg=Bash for tasks that run "
                         "commands). Ignored with --runner")
    ap.add_argument("--out", default=None,
                    help="results directory (default: <repo>/.ablation/<timestamp>)")
    ap.add_argument("--keep-worktrees", action="store_true",
                    help="leave each run's worktree in the temp dir for inspection")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the plan and the exact agent command, run nothing, write nothing")
    args = ap.parse_args()

    if args.runs < 1:
        print("--runs must be at least 1 per arm.", file=sys.stderr)
        return 2

    try:
        root = repo_root(Path(args.repo).resolve())
    except Exception:
        print(f"Not a git repository: {Path(args.repo).resolve()}", file=sys.stderr)
        print("Ablation needs git: the experiment runs in worktrees.", file=sys.stderr)
        return 2

    task_path = Path(args.task_file)
    if not task_path.is_file():
        print(f"Task file not found: {task_path}", file=sys.stderr)
        return 2
    prompt = task_path.read_text(encoding="utf-8").strip()
    if not prompt:
        print("The task file is empty. The probe task decides whether this experiment "
              "can detect anything; it cannot be blank.", file=sys.stderr)
        return 2

    try:
        cmd, use_shell = build_command(args.model, args.runner, args.claude_arg)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    targets = layer_targets(root, args.scope)
    if not targets:
        print(f"No {args.scope}-scope AI layer artifacts under {root}.")
        print("Nothing to ablate, so there is nothing to test.")
        return 1

    sha = head_sha(root)
    print(f"repo    {root}")
    print(f"base    {sha[:12]}" + ("   (WORKING TREE IS DIRTY: worktrees are built from "
                                   "HEAD, so uncommitted edits are NOT under test)"
                                   if is_dirty(root) else ""))
    print(f"scope   {args.scope} ({len(targets)} files stripped in the stripped arm)")
    for t in targets[:12]:
        print(f"          - {t['path']}")
    if len(targets) > 12:
        print(f"          ... and {len(targets) - 12} more")

    deps = build_dependencies(root, targets)
    if deps:
        print("\nBUILD DEPENDENCY WARNING - this repo's own source reads its AI layer:")
        for d in deps[:5]:
            print(f"          {d}")
        print("        The stripped arm may fail to build. That is a broken experiment,")
        print("        not an agent regression. Consider --scope always.")

    total = args.runs * 2
    print(f"\nplan    {args.runs} control + {args.runs} stripped = {total} agent runs, "
          f"{args.jobs} at a time")
    print(f"        model {args.model or '(session default)'}, timeout {args.timeout}s each")
    print(f"        agent   {cmd if use_shell else ' '.join(cmd)}   (prompt on stdin)")
    print("        your tracked files are never edited; every run is a throwaway worktree,")
    print(f"        results go to {args.out or (root / '.ablation' / '<timestamp>')} (self-ignored)")
    if not args.runner and "--allowedTools" not in args.claude_arg:
        print("        note: acceptEdits approves file edits, not arbitrary shell commands. If")
        print("        the task must run tests or a build, add --claude-arg=--allowedTools "
              "--claude-arg=Bash")
    if args.dry_run:
        print("\n--dry-run: nothing executed, nothing written.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    out = Path(args.out) if args.out else root / ".ablation" / stamp
    out.mkdir(parents=True, exist_ok=True)
    # Self-ignoring results dir: nothing tracked in the user's repo is edited.
    abl = root / ".ablation"
    if abl.exists() and not (abl / ".gitignore").exists():
        (abl / ".gitignore").write_text("*\n", encoding="utf-8")

    jobs = [(arm, i) for arm in (CONTROL, STRIPPED) for i in range(1, args.runs + 1)]
    print(f"\nrunning {total} sessions, writing to {out}\n")
    records: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {
            pool.submit(run_one, root, sha, arm, i, prompt, targets,
                        cmd, use_shell, args.timeout, args.keep_worktrees): (arm, i)
            for arm, i in jobs
        }
        for fut in concurrent.futures.as_completed(futures):
            arm, i = futures[fut]
            rec = fut.result()
            records.append(rec)
            mark = "ok " if rec["ok"] else "!! "
            print(f"  {mark} {arm}/{i}  {rec['duration_s']}s  "
                  f"{len(rec.get('files_changed') or [])} files  {rec.get('note', '')}")

    records.sort(key=lambda r: (r["arm"], r["index"]))
    for rec in records:
        if rec.get("diff"):
            (out / f"{rec['arm']}-{rec['index']}.diff").write_text(rec["diff"], encoding="utf-8")

    summary = {
        "repo": str(root), "base_sha": sha, "scope": args.scope,
        "runs_per_arm": args.runs, "model": args.model,
        "agent_command": cmd if use_shell else " ".join(cmd),
        "prompt": prompt, "stripped_files": [t["path"] for t in targets],
        "build_dependency_warnings": deps,
        "runs": [{k: v for k, v in r.items() if k != "diff"} for r in records],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "task.md").write_text(prompt, encoding="utf-8")

    good = [r for r in records if r["ok"]]
    costs = [r.get("cost_usd") for r in records if isinstance(r.get("cost_usd"), (int, float))]
    print(f"\n{len(good)}/{total} runs produced changes")
    if costs:
        print(f"cost    ${sum(costs):.2f} across {len(costs)} runs")
    print(f"results {out}")

    by_arm = {a: [r for r in good if r["arm"] == a] for a in (CONTROL, STRIPPED)}
    if not by_arm[CONTROL] or not by_arm[STRIPPED]:
        print("\nAt least one arm produced nothing usable. Do not grade this: an empty "
              "arm is a broken experiment, not a finding. Check stderr_tail in "
              "summary.json, then re-run.")
        return 1
    if len(good) < total:
        print("\nSome runs failed. Grade only the arms that completed, and say so in "
              "the report: unequal run counts weaken every comparison drawn from them.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
