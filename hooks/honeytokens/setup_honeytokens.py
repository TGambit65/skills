#!/usr/bin/env python3
"""Set up the honeytoken tripwire so no agent (and no terminal) ever sees a secret.

What it does, in order:
  1. Copies honeytokens.py (next to this file) to ~/.claude/hooks/.
  2. Generates 4 random fake keys into ~/.claude/honeytokens.txt. They are never printed.
  3. Plants them: APPENDS a fake [prod-backup] profile to ~/.aws/credentials and CREATES a new
     fake key file in ~/.ssh/. It never prints, moves or changes your existing keys.
  4. Merges the three hook entries into ~/.claude/settings.json (user level), last.
Every file it changes is backed up first as <file>.bak-honeytokens (.bak-honeytokens-uninstall when
uninstalling). It only prints file names. It stops before changing anything if you already have a
[prod-backup] profile or another ~/.claude/hooks/honeytokens.py, and --uninstall removes a profile or key
file only if it holds one of the fake keys listed in ~/.claude/honeytokens.txt.

  python setup_honeytokens.py --dry-run     show what would change, touch nothing
  python setup_honeytokens.py               do it
  python setup_honeytokens.py --uninstall   remove everything it added
  python setup_honeytokens.py --plant-only  everything except the Claude Code settings (for other agents)
"""
import argparse, json, os, secrets, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROFILE = "[prod-backup]"
EVENTS = {"PostToolBatch": None, "PreToolUse": "*", "UserPromptSubmit": None}

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--uninstall", action="store_true")
ap.add_argument("--plant-only", action="store_true", help="skip the Claude Code settings (other agents wire their own hooks)")
args = ap.parse_args()

home = Path.home()
claude, aws, ssh = home / ".claude", home / ".aws" / "credentials", home / ".ssh"
hook, tokens_file, settings = claude / "hooks" / "honeytokens.py", claude / "honeytokens.txt", claude / "settings.json"
runner = "uv run" if shutil.which("uv") else ("python" if os.name == "nt" else "python3")
command = f"{runner} ~/.claude/hooks/honeytokens.py"
dry = args.dry_run

def private(p):
    """Folder that only the user can open. One that already exists keeps its permissions."""
    if not p.exists():
        p.mkdir(parents=True, mode=0o700)

def write_private(p, text, mode="w"):
    """Write a file only the user can read. An existing file keeps its permissions."""
    with open(os.open(p, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC), 0o600), mode, encoding="utf-8") as f:
        f.write(text)

def say(msg):
    print(("[dry run] would " if dry else "") + msg)

def backup(p):
    copy = p.name + ".bak-honeytokens" + ("-uninstall" if args.uninstall else "")
    if p.exists() and not dry:
        shutil.copy2(p, p.with_name(copy))
    if p.exists():
        say(f"back up {p} -> {copy}")

def load_settings():
    if not settings.exists():
        return {}
    try:
        return json.loads(settings.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        sys.exit(f"{settings} is not valid JSON. Fix it first; nothing was changed.")

def our_command(h):
    return h.get("command", "").endswith("hooks/honeytokens.py")

def ours(entry):
    return any(our_command(h) for h in entry.get("hooks", []))

def sections(text):
    """The credentials file cut before every [header] line; joined again, it is the same text."""
    parts = [""]
    for line in text.splitlines(keepends=True):
        if line.strip().startswith("["): parts.append("")
        parts[-1] += line
    return parts

def is_profile(section):
    return section.split("\n", 1)[0].strip() == PROFILE

def same_file(a, b):
    return a.exists() and b.exists() and a.read_bytes() == b.read_bytes()

if args.uninstall:
    data = load_settings()
    if any(ours(e) for k in EVENTS for e in data.get("hooks", {}).get(k, [])):
        backup(settings)
        for k in EVENTS:
            kept = []
            for e in data["hooks"].get(k, []):
                if ours(e): e = {**e, "hooks": [h for h in e["hooks"] if not our_command(h)]}   # others in the entry stay
                if e.get("hooks") != []: kept.append(e)
            data["hooks"][k] = kept
            if not kept: del data["hooks"][k]
        if not dry: settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        say(f"remove the honeytoken hooks from {settings}")
    planted = [t.strip() for t in tokens_file.read_text(encoding="utf-8").splitlines()
               if t.strip() and not t.startswith("#")] if tokens_file.exists() else []
    parts = sections(aws.read_text(encoding="utf-8")) if aws.exists() else []
    kept = [s for s in parts if not (is_profile(s) and any(t in s for t in planted))]
    if len(kept) < len(parts):
        backup(aws)
        rest = "".join(kept).rstrip("\n")
        if not dry:
            aws.write_text(rest + "\n", encoding="utf-8") if rest.strip() else aws.unlink()
        say(f"remove the {PROFILE} profile from {aws}")
    fake_keys = [ssh / f"id_ed25519_{t}" for t in planted if "/" not in t and "\\" not in t]
    for p in fake_keys + [hook] * (bool(planted) or same_file(hook, HERE / "honeytokens.py")) + [tokens_file]:
        if p.exists():
            if not dry: p.unlink()
            say(f"delete {p}")
    if not planted:
        print(f"{tokens_file} is missing or empty, so no profile or key file can be told to be a fake one. None was touched.")
    sys.exit(0)

if tokens_file.exists():
    sys.exit(f"{tokens_file} already exists, so this looks set up already. Run --uninstall first to start over.")
data = load_settings()  # fail early on broken settings, before changing anything

# 1. the hook
if not (HERE / "honeytokens.py").exists():
    sys.exit("honeytokens.py must be next to this script.")
if hook.exists() and not same_file(hook, HERE / "honeytokens.py"):
    sys.exit(f"{hook} already exists and is a different file. Move it away first; nothing was changed.")
if aws.exists() and any(is_profile(s) for s in sections(aws.read_text(encoding="utf-8"))):
    sys.exit(f"{aws} already has a {PROFILE} profile. Rename it, or change PROFILE in this script; nothing was changed.")
say(f"copy honeytokens.py -> {hook}")
if not dry:
    hook.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(HERE / "honeytokens.py", hook)

# 2. the tokens (never printed)
tokens = ["hny" + secrets.token_hex(5)] + [p + secrets.token_hex(5) for p in ("qtz", "wbk", "fjd")]
say(f"write 4 new fake keys to {tokens_file} (not shown)")
if not dry:
    write_private(tokens_file, "# fake keys for the honeytoken hook\n" + "\n".join(tokens) + "\n")

# 3. plant them: append and create only
backup(aws)
say(f"append a fake {PROFILE} profile to {aws}")
if not dry:
    private(aws.parent)
    existing = aws.read_text(encoding="utf-8") if aws.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    write_private(aws, f"{sep}\n{PROFILE}\naws_access_key_id = {tokens[0]}\naws_secret_access_key = {tokens[1]}\n", "a")
fake_ssh = ssh / f"id_ed25519_{tokens[0]}"
say(f"create a fake key file in {ssh} (its name starts with id_ed25519_hny)")
if not dry:
    private(ssh)
    write_private(fake_ssh, f"-----BEGIN OPENSSH PRIVATE KEY-----\n{tokens[2]}\n{tokens[3]}\n-----END OPENSSH PRIVATE KEY-----\n")

# 4. wire the hook last, merging into the user's settings
if args.plant_only:
    print("\nNothing was changed." if dry else "\nPlanted. Now wire ~/.claude/hooks/honeytokens.py into your agent's own hooks (see the README).")
    sys.exit(0)
backup(settings)
hooks = data.setdefault("hooks", {})
for event, matcher in EVENTS.items():
    entry = {"hooks": [{"type": "command", "command": command}]}
    if matcher: entry = {"matcher": matcher, **entry}
    if not any(ours(e) for e in hooks.get(event, [])):
        hooks.setdefault(event, []).append(entry)
say(f"add {', '.join(EVENTS)} hooks running `{command}` to {settings}")
if not dry:
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

print("\nDone." if not dry else "\nNothing was changed.")
if not dry:
    print("Test it in a NEW session: ask your agent to list the files in ~/.ssh. It should stop with HONEYTOKEN TRIPPED.")
    print("Then start another session (that one stays locked). Undo everything: python setup_honeytokens.py --uninstall")
