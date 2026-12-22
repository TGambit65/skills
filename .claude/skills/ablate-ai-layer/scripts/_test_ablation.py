#!/usr/bin/env python3
"""Tests for map_layer.py and run_ablation.py: throwaway git repos, a fake agent, no network.

  python _test_ablation.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import map_layer as ml          # noqa: E402
import run_ablation as ra       # noqa: E402

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, got, want) -> None:
    global CHECKS
    CHECKS += 1
    if got != want:
        FAILURES.append(f"{name}: got {got!r}, wanted {want!r}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          cwd=str(cwd), check=True, capture_output=True, text=True).stdout


def make_repo(tmp: Path) -> Path:
    root = tmp / "repo"
    files = {
        "CLAUDE.md": "Rules.\n@docs/style.md\nAsk @someone. `@docs/span.md`\n```\n@docs/fence.md\n```\n",
        "GEMINI.md": "gemini rules\n",
        "docs/style.md": "See @deeper.md\n",
        "docs/deeper.md": "deep\n",
        "docs/span.md": "x\n",
        "docs/fence.md": "x\n",
        "sub/CLAUDE.md": "sub rules\n",
        "sub/AGENTS.md": "sub agents\n",
        "sub/.claude/rules/a.md": "nested rule\n",
        "node_modules/p/CLAUDE.md": "not ours\n",
        ".claude/skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\n",
        ".claude/skills/s/templates/CLAUDE.md": "a template, not a rule\n",
        "app.py": "print(1)\n",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A", "-f")
    git(root, "commit", "-q", "-m", "base")
    return root


AGENT = '''import pathlib, subprocess, sys
sys.stdin.read()
pathlib.Path("app.py").write_text("print(2)\\n")
if pathlib.Path("CLAUDE.md").exists():
    pathlib.Path("CLAUDE.md").write_text("edited\\n")
if "commit" in sys.argv:
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.invalid",
                    "commit", "-qm", "done"], check=True)
print("ok")
'''


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        root = make_repo(tmp)
        found = {i["path"]: i for i in ml.iter_matches(root)}
        odd = tmp / "odd"
        (odd / "sub/.claude/rules/x.md").mkdir(parents=True)
        (odd / "CLAUDE.md").write_text("ask @~nosuchuser/notes.md\n", encoding="utf-8")
        try:
            (odd / "sub/CLAUDE.md").symlink_to("gone.md")
        except OSError:
            pass                                    # no right to create links here
        check("dead links, folders named like files and unknown users are skipped",
              [i["path"] for i in ml.iter_matches(odd)], ["CLAUDE.md"])
        check("root files are always loaded",
              [found.get(p, {}).get("kind") for p in ("CLAUDE.md", "GEMINI.md")], [ml.ALWAYS] * 2)
        nested = {"sub/CLAUDE.md", "sub/AGENTS.md", "sub/.claude/rules/a.md"}
        check("subfolder files are found", nested - found.keys(), set())
        check("and are not counted as always loaded",
              {found[p]["kind"] for p in nested if p in found}, {ml.ONDEMAND})
        check("dependencies and skill templates are not",
              [p for p in found if "node_modules" in p or "templates" in p], [])
        check("imports are followed, except in code",
              {p for p, i in found.items() if i.get("imported")}, {"docs/style.md", "docs/deeper.md"})
        check("an import is always loaded", found.get("docs/style.md", {}).get("kind"), ml.ALWAYS)

        targets = {i["path"] for i in ra.layer_targets(root, "always")}
        check("the stripped arm loses the rules and keeps the documents", targets,
              {"CLAUDE.md", "GEMINI.md"} | nested)

        agent, task = tmp / "agent.py", tmp / "task.md"
        agent.write_text(AGENT, encoding="utf-8")
        task.write_text("do it", encoding="utf-8")
        for mode in ("commit", "leave"):
            out = tmp / f"out-{mode}"
            r = subprocess.run(
                [sys.executable, str(HERE / "run_ablation.py"), str(root), "--task-file", str(task),
                 "--runs", "1", "--out", str(out),
                 "--runner", f'"{sys.executable}" "{agent}" {mode}'],
                capture_output=True, text=True)
            check(f"{mode}: both arms usable", (r.returncode, r.stderr), (0, ""))
            diffs = {p.name: p.read_text(encoding="utf-8") for p in out.glob("*.diff")}
            check(f"{mode}: one diff per arm", sorted(diffs), ["control-1.diff", "stripped-1.diff"])
            check(f"{mode}: the work is in each", all("print(2)" in d for d in diffs.values()), True)
            check(f"{mode}: nothing tells the arms apart", len(set(diffs.values())), 1)
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            removed = {r["arm"]: set(r["removed"]) for r in summary["runs"]}
            check(f"{mode}: only the stripped arm loses the layer", removed, {"control": set(), "stripped": targets})
            check(f"{mode}: and the summary lists it", set(summary["stripped_files"]), targets)
        check("the user's repo is untouched",
              (git(root, "status", "--porcelain"), git(root, "worktree", "list").count("\n")), ("", 1))
    for f in FAILURES:
        print("FAIL " + f)
    print(f"{CHECKS - len(FAILURES)} of {CHECKS} checks passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main())
