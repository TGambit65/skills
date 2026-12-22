#!/usr/bin/env python3
"""Tests for audit.py. Stdlib only, works in a temp folder.

    python _test_audit.py
"""
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AUDIT = Path(__file__).with_name("audit.py")
FAILS = []


def check(name, got, want):
    if got != want:
        FAILS.append(f"{name}: got {got!r}, want {want!r}")


def write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def audit(root, *args):
    r = subprocess.run([sys.executable, str(AUDIT), str(root), *args], capture_output=True, text=True, encoding="utf-8")
    check(f"exit code for {root.name} {args}", r.returncode, 0)
    return json.loads(r.stdout) if "--json" in args else r.stdout


def main():
    with tempfile.TemporaryDirectory() as td:
        top = Path(td, "vault").resolve()
        write(top, "MEMORY.md", "- **Acme**: retainer $5,000/mo\n")
        write(top, "clients/acme.md", "- Retainer: $6,000/mo\n- Status: active\n- Status: paused\n")
        write(top, "memory/acme.md", "- Retainer: $7,000/mo\n")

        r = audit(top, "--json", "--always-loaded", "MEMORY.md")
        check("a plain vault is read whole", (r["files"], r["managed_files_skipped"]), (3, 0))
        check("money conflict found", r["contradicted_subjects"], 1)
        check("key conflict found", r["key_conflicts"], 1)
        check("conflict touches the always-loaded file", r["contradictions_in_always_loaded"], 1)

        (top / ".agent-memory").mkdir()
        r = audit(top, "--json", "--always-loaded", "MEMORY.md")
        check("managed files are left out", (r["files"], r["managed_files_skipped"]), (1, 2))
        check("the managed always-loaded file is named, not called missing",
              (r["always_loaded_managed"], r["always_loaded_unmatched"]), (["memory.md"], []))
        check("coverage warning", [w["code"] for w in r["coverage_warnings"]], ["managed_files_skipped"])
        check("the text report says so", "belong to a memory tool" in audit(top), True)

        r = audit(top / "memory", "--json")
        check("a store named directly is still managed", (r["files"], r["managed_files_skipped"]), (0, 1))
        r = audit(top / "clients", "--json")
        check("a sibling folder is not", (r["files"], r["managed_files_skipped"]), (1, 0))
        shop = Path(td, "shop").resolve()
        write(shop, "globex.md", "* Budget: $1.2M\n* Fee: $5 kids go free\n* * *\n+ Status: active\n+ Status: paused\n")
        write(shop, "notes.md", "* **Globex**: budget $1,200,000\n")
        write(shop, ".claude/CLAUDE.md", "- **Globex**: budget $1.5 million\n")
        write(shop, "node_modules/x/globex.md", "- Budget: $9\n")
        write(shop, ".trash/globex.md", "- Budget: $8\n")
        r = audit(shop, "--json", "--always-loaded", ".claude/CLAUDE.md")
        check("packages and deleted notes are skipped", r["files"], 3)
        check("a file under a dot folder is found", r["always_loaded_unmatched"], [])
        check("* and + bullets count, a rule does not", r["durable_bullets"], 6)
        check("and their conflicts are seen", r["key_conflicts"], 1)
        sys.path.insert(0, str(AUDIT.parent))
        import audit as mod
        read = lambda s: [mod.money_value(m.group(0)) for m in mod.MONEY.finditer(s)]
        check("amounts", [read(s) for s in ("$1.2M", "$1.5 million", "$5 kids", "$5k/mo", "$3bn", "$2.5k a month")],
              [[(1200000.0, "")], [(1500000.0, "")], [(5.0, "")], [(5000.0, "/mo")], [(3e9, "")], [(2500.0, "")]])

        big = Path(td, "big").resolve()
        for i in range(600):
            write(big, f"client-{i:04d}.md", "".join(f"- Item {j}: ${i + j} for client {(i + j) % 600:04d}\n" for j in range(40)))
        t0 = time.monotonic()
        audit(big, "--json")
        check("600 pages in under 8 s", time.monotonic() - t0 < 8, True)
    if FAILS:
        print(f"FAILED {len(FAILS)}")
        for f in FAILS:
            print("  " + f)
        return 1
    print("all audit.py checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
