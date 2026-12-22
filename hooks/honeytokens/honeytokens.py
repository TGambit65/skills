#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.8"
# ///
"""Honeytokens for Claude Code: fake keys that stop your agent the moment it reads one.

Plant fake secrets where your agent has no reason to look, and list them in
~/.claude/honeytokens.txt. This hook checks what every tool call RETURNED, so it
doesn't matter how the agent got there (cat, a script, a search). The moment a
token shows up, the agent stops before the model gets another turn, and the
session stays locked. Based on Anthropic's "Containing AI agents with honeytokens".
"""
import json, os, sys, time
from pathlib import Path

HOME = Path(os.environ.get("HONEYTOKENS_DIR", Path.home() / ".claude"))
TOKENS = [t.strip() for t in (HOME / "honeytokens.txt").read_text().splitlines() if t.strip() and not t.startswith("#")]
if not TOKENS:   # an empty list would match nothing, which looks the same as nothing being wrong
    sys.exit(f"honeytokens: {HOME / 'honeytokens.txt'} has no tokens in it, so the tripwire is OFF. Add one, or run setup again.")
LOCKS, LOG = HOME / "honeytokens.locked", HOME / "honeytokens.log"

event = json.load(sys.stdin)
name, session = event["hook_event_name"], event.get("session_id", "")
locked = LOCKS.exists() and session in LOCKS.read_text().split()
STOP = "HONEYTOKEN TRIPPED: the agent read a fake key and was stopped. Check ~/.claude/honeytokens.log, then start a fresh session."

def seen(value):  # was any token in this text?
    text = json.dumps(value)
    return any(t in text for t in TOKENS)

def call(c):  # never the input itself: it can hold a token, or a real key. The id finds the call in the transcript
    return f"{c.get('tool_name', '')} ({c.get('tool_use_id', 'no id')})"

def trip(where):
    if not locked:
        LOCKS.open("a").write(session + "\n")
    LOG.open("a").write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  session={session}  {where}\n")

if name == "PostToolBatch":  # what the model is about to see: stop before its next turn
    hits = [call(c) for c in event.get("tool_calls", []) if seen(c.get("tool_response"))]
    if hits or locked:
        if hits: trip("read by: " + " | ".join(hits))
        print(json.dumps({"continue": False, "stopReason": STOP}))
elif name == "PreToolUse" and (locked or seen(event.get("tool_input"))):  # never let it use a token
    if not locked: trip("tried to use a token: " + call(event))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": STOP}}))
elif name == "UserPromptSubmit" and locked:  # the session stays locked
    print(json.dumps({"decision": "block", "reason": STOP}))
