#!/usr/bin/env python3
"""Run every check this repo has and print one PASS/FAIL line per check.

    python3 tools/test_all.py            # everything
    python3 tools/test_all.py --quick    # contracts, hooks corpus and version-bump tests only

Exit 0 only when every check passes. Each test script runs from its own skill folder, the
way its docstring says to run it. Zero dependencies; Python 3.8+.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SK = ROOT / ".claude" / "skills"

# (label, cwd, argv). Order: cheap and broad first. --quick runs only the labels in QUICK.
QUICK = {"contracts", "hooks corpus", "version-bump check"}
CHECKS = [
    ("contracts", ROOT, [sys.executable, "tools/check_contracts.py"]),
    ("hooks corpus", ROOT, [sys.executable, "hooks/_test_hooks.py"]),
    ("honeytokens hook", ROOT, [sys.executable, "hooks/honeytokens/test_honeytokens.py"]),
    ("honeytokens setup", ROOT, [sys.executable, "hooks/honeytokens/test_setup.py"]),
    ("version-bump check", ROOT, [sys.executable, "tools/_test_version_bump.py"]),
    ("drive-screen autodrive", SK / "drive-screen", [sys.executable, "scripts/_test_autodrive.py"]),
    ("drive-screen screenctl", SK / "drive-screen", [sys.executable, "scripts/_test_screenctl.py"]),
    ("ablate-ai-layer", SK / "ablate-ai-layer", [sys.executable, "scripts/_test_ablation.py"]),
    ("edit-video captions and finalize", SK / "edit-video", [sys.executable, "scripts/_test_edit_video.py"]),
    ("edit-video media (needs numpy, scipy, soundfile, ffmpeg)", SK / "edit-video", [sys.executable, "scripts/_test_edit_video_media.py"]),
    ("second-brain-audit scanner", SK / "second-brain-audit", [sys.executable, "scripts/_test_audit.py"]),
    ("agent-experience report and exporter", SK / "agent-experience", [sys.executable, "scripts/_test_agent_experience.py"]),
    ("agent-config-audit scanner", SK / "agent-config-audit", [sys.executable, "scripts/_test_agent_config_audit.py"]),
    ("agent-config-audit commit scan", SK / "agent-config-audit", [sys.executable, "scripts/_test_scan_commit.py"]),
    ("dark-factory audit runner", SK / "build-dark-factory", [sys.executable, "scripts/_test_audit_runner.py"]),
    ("dark-factory doctor", SK / "build-dark-factory", [sys.executable, "scripts/_test_factory_doctor.py"]),
    ("dark-factory runner (slow)", SK / "build-dark-factory", [sys.executable, "scripts/_test_runner.py"]),
]


def main(argv: list[str]) -> int:
    """Run every check (or only the quick ones) and print one PASS/FAIL line each."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true", help="contracts, hooks corpus and version-bump tests only")
    args = ap.parse_args(argv)

    failed = ran = skipped = 0
    for label, cwd, cmd in CHECKS:
        if args.quick and label not in QUICK:
            print(f"SKIP  {label}")
            skipped += 1
            continue
        ran += 1
        r = None
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=1800)
            code = r.returncode
            tail = (r.stdout.strip().splitlines() or r.stderr.strip().splitlines() or [""])[-1]
        except subprocess.TimeoutExpired:
            code, tail = 124, "timed out"
        except FileNotFoundError as e:
            code, tail = 127, str(e)
        status = "PASS" if code == 0 else "FAIL"
        failed += code != 0
        print(f"{status}  {label:28} {time.time() - t0:6.1f}s  {tail[:100]}")
        if code != 0 and r is not None:
            print("      " + "\n      ".join((r.stdout + r.stderr).strip().splitlines()[-15:]))
    note = f" ({skipped} skipped, not run)" if skipped else ""
    print(f"\n{'PASS' if not failed else 'FAIL'}: {ran - failed}/{ran} checks green{note}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
