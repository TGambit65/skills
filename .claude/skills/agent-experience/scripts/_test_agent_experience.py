#!/usr/bin/env python3
"""Tests for the report and the Langfuse exporter, with a made-up platform. No network, no dependencies.

    python3 scripts/_test_agent_experience.py
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAILS = []


def check(name, got, want):
    if got != want:
        FAILS.append(name)
        print(f"FAIL  {name}\n      got  {got!r}\n      want {want!r}")


def report(sessions, labels):
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "s.json").write_text(json.dumps(sessions), encoding="utf-8")
        (d / "l.json").write_text(json.dumps(labels), encoding="utf-8")
        r = subprocess.run([sys.executable, str(HERE / "ax_report.py"), str(d / "s.json"), str(d / "l.json"),
                            "--out", str(d / "r.md")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return (d / "r.md").read_text(encoding="utf-8"), r.stderr


def test_report():
    sessions = [{"session_id": f"s{i}", "turns": [{"i": 0}]} for i in range(4)]
    good = {"turns": [], "confirmed_intent_turn": 0, "resolved_in_chat": True}
    labels = [{**good, "session_id": "s0", "intent": "buy", "ask": "a | b\nc", "why": "ok <img src=x>"},
              {**good, "session_id": "s1", "intent": "buy", "resolved_in_chat": False},
              {**good, "session_id": "s2", "intent": "other"}, {**good, "session_id": "s3", "intent": "other"},
              {**good, "session_id": "nope", "intent": "buy"}]
    text, err = report(sessions, labels)
    check("out of scope is left out of the shares", "50% confirmed success" in text and "50% failure" in text, True)
    check("and still counted", "of 2 in scope; 2 other" in text, True)
    check("a row of only out-of-scope talks has no shares", "| other | 2 | - | - | - |" in text, True)
    row = next(line for line in text.splitlines() if "a \\| b" in line)
    check("text stays in its cell", row.replace("\\|", "").count("|"), 10)
    check("no HTML from a conversation", "<img" in text, False)
    check("a label for an unknown session is reported", ("nope" in err, "nope" in text), (True, True))


NOW = datetime.now(timezone.utc)


def at(days):
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Reply:
    def __init__(self, code, body, headers=None):
        self.status_code, self.body, self.headers = code, body, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self.body


def exporter(rows, busy=0, auth=True):
    """langfuse.py wired to `rows`. Returns the module and the list of requests it made."""
    calls = []
    left = [busy]

    def get(url, params, auth, timeout):
        if left[0]:
            left[0] -= 1
            return Reply(429, {}, {"retry-after": "3"})
        calls.append(params)
        if url.endswith("/metrics"):
            return Reply(200, {"data": []})
        hits = [r for r in rows if params["fromStartTime"] <= r["startTime"] < params["toStartTime"]]
        hits = [r for r in hits if (r["type"] == "TOOL") == (params.get("type") == "TOOL")]
        for f in json.loads(params.get("filter", "[]")):
            hits = [r for r in hits if r[f["column"]] in f["value"]]
        if "io" not in params["fields"].split(","):
            hits = [{k: v for k, v in r.items() if k not in ("input", "output")} for r in hits]
        return Reply(200, {"data": hits, "meta": {}})

    httpx, dotenv = types.ModuleType("httpx"), types.ModuleType("dotenv")
    httpx.get, httpx.TransportError = get, ConnectionError
    dotenv.load_dotenv = lambda *_: None
    sys.modules.update(httpx=httpx, dotenv=dotenv)
    spec = importlib.util.spec_from_file_location("ax_langfuse", HERE.parent / "exporters" / "langfuse.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if auth:
        mod._auth = lambda: ("k", "s")
    mod.slept = []
    mod.time = types.SimpleNamespace(sleep=mod.slept.append)
    return mod, calls


def turn(session, n, days, kind="SPAN", **more):
    return {"traceId": f"{session}-{n}", "sessionId": session, "type": kind, "name": "t", "startTime": at(days),
            "input": f"hi {n}", "output": "yo", "metadata": {}, "version": "v1", **more}


def options(**over):
    base = dict(since="2d", limit=None, sample=None, seed=7, agent_version=None, version_key="agent_version",
                turn_name=None, events=None, max_result_chars=4000)
    return argparse.Namespace(**{**base, **over})


def test_exporter():
    rows = [turn("long", 0, 2.5), turn("long", 1, 1.5), turn("long", 1, 1.5, "TOOL"), turn("old", 0, 4)]
    rows += [turn(f"c{i}", 0, 1 - i / 100) for i in range(10)]

    mod, _ = exporter(rows)
    got = {s["session_id"]: s for s in mod.build_sessions(options())}
    check("a talk that began before the window is whole", [t["user"] for t in got["long"]["turns"]], ["hi 0", "hi 1"])
    check("with its tool calls", len(got["long"]["turns"][1]["tool_calls"]), 1)
    check("a talk that ended before the window is left out", "old" in got, False)

    mod, calls = exporter(rows)
    got = mod.build_sessions(options(limit=2))
    check("--limit keeps the newest", [s["session_id"] for s in got], ["c8", "c9"])
    texts = [c for c in calls if "io" in c.get("fields", "")]
    check("and only their text is downloaded", all("filter" in c for c in texts) and len(texts), 2)

    pick = lambda: [s["session_id"] for s in exporter(rows)[0].build_sessions(options(sample=3))]
    check("the same seed gives the same sample", (pick() == pick(), len(pick())), (True, 3))

    mod, _ = exporter(rows, busy=2)
    check("a busy platform is asked again", (len(mod.build_sessions(options())), mod.slept), (11, [3, 3]))
    mod, _ = exporter(rows, busy=99)
    try:
        mod.build_sessions(options())
        check("and given up on in the end", "no error", "error")
    except RuntimeError as e:
        check("and given up on in the end", e.args, (429,))


def test_scores():
    """Two scores of one trace on either side of a split, and a window too full to split further."""
    mod, _ = exporter([])
    start, end = NOW - timedelta(hours=8), NOW
    rows = [(start + timedelta(hours=1), 0), (start + timedelta(hours=7), 1), (start + timedelta(hours=7), 1)]

    def get(_, params, full=timedelta(hours=8)):
        q = json.loads(params["query"])
        a, b = (datetime.fromisoformat(q[k].replace(".000Z", "+00:00")) for k in ("fromTimestamp", "toTimestamp"))
        if b - a >= full:
            return {"data": [{}] * 1000}
        values = [v for t, v in rows if a <= t < b]
        return {"data": [{"traceId": "t", "name": "n", "avg_value": sum(values) / len(values), "count_count": str(len(values))}]
                if values else []}
    mod._get = get
    check("a split window keeps every score", mod.fetch_scores(start, end), {"t": {"n": 0.667}})
    mod._get = lambda _, params: get(_, params, timedelta(0))
    try:
        mod.fetch_scores(start, start + timedelta(seconds=9))
        check("missing scores are not hidden", "no error", "error")
    except SystemExit as e:
        check("missing scores are not hidden", "Nothing was written" in str(e), True)


def test_transport():
    os.environ.update(LANGFUSE_PUBLIC_KEY="k", LANGFUSE_SECRET_KEY="s")
    for host, allow, sent in (("https://x.example", "", True), ("http://localhost:3000", "", True),
                              ("http://x.example", "", False), ("http://localhost.x.example", "", False),
                              ("http://x.example", "1", True)):
        os.environ.update(LANGFUSE_HOST=host, LANGFUSE_ALLOW_HTTP=allow)
        try:
            got = exporter([], auth=False)[0]._auth() == ("k", "s")
        except SystemExit:
            got = False
        check(f"keys go to {host} {allow}", got, sent)
    for name in ("LANGFUSE_HOST", "LANGFUSE_ALLOW_HTTP", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        os.environ.pop(name)


def test_chat_reopened():
    spec = importlib.util.spec_from_file_location("ax_report", HERE / "ax_report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    kinds = ["site_search", "chat_opened", "site_search", "chat_closed", "site_search", "chat_opened", "site_search"]
    events = [{"type": k, "ts": n} for n, k in enumerate(kinds)]
    check("only searches while the chat is open count", mod.self_serve_mid_chat(events, {"site_search"}), 2)


if __name__ == "__main__":
    test_scores()
    test_transport()
    test_chat_reopened()
    test_report()
    test_exporter()
    if FAILS:
        sys.exit(f"{len(FAILS)} failed")
    print("all agent-experience checks passed")
