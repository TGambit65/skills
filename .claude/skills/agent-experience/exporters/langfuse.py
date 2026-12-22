# /// script
# requires-python = ">=3.10"
# dependencies = ["httpx>=0.27", "python-dotenv>=1.0"]
# ///
"""Langfuse exporter: whole conversations, one object per session, in the format in
references/sessions-format.md. Also the model to copy when writing an exporter for another platform.

  uv run langfuse.py --sample 10 --seed 7 --out .ax/sessions.json
  uv run langfuse.py --limit 500 --out .ax/sessions.json
  uv run langfuse.py --since 2d --agent-version v2 --events data/events.jsonl --out .ax/sessions.json

Needs LANGFUSE_HOST (or LANGFUSE_BASE_URL), LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, from the
environment or a .env file in the current directory. The host has to be https, or on this machine; for a
self-hosted Langfuse on a network you trust, LANGFUSE_ALLOW_HTTP=1 sends the keys over plain http.

A turn is one trace in the session (its root observation's input and output). Tool calls are the trace's
TOOL observations. --since picks conversations with a turn in that window and exports them whole, looking
up to 7 days further back for how they began. Texts are only downloaded for the conversations you keep. Scores are every numeric score on the trace, whatever your judge calls them.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv

load_dotenv(Path.cwd() / ".env")
HOST = (os.environ.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_BASE_URL") or "https://cloud.langfuse.com").rstrip("/")


def _auth() -> tuple[str, str]:
    url = urlsplit(HOST)
    if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1") \
            and os.environ.get("LANGFUSE_ALLOW_HTTP") != "1":
        raise SystemExit(f"{HOST} is not https, so the keys would cross the network readable. Use https, or set "
                         "LANGFUSE_ALLOW_HTTP=1 if you trust that network.")
    try:
        return os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]
    except KeyError as e:
        raise SystemExit(f"Missing {e.args[0]}: set it in the environment or a .env file in this directory.")


LOOKBACK = timedelta(days=7)    # how far before --since a conversation may have begun
TRIES = 6


def _get(path: str, params: dict) -> dict:
    """GET, trying again when the platform says it is busy or the line drops."""
    for attempt in range(1, TRIES + 1):
        wait = min(2 ** attempt, 60)
        try:
            r = httpx.get(f"{HOST}{path}", params=params, auth=_auth(), timeout=120)
        except httpx.TransportError:
            if attempt == TRIES:
                raise
        else:
            if r.status_code not in (429, 502, 503, 504) or attempt == TRIES:
                r.raise_for_status()
                return r.json()
            asked = r.headers.get("retry-after", "")
            if asked.isdigit():
                wait = min(int(asked), 60)
        time.sleep(wait)
    raise AssertionError("unreachable")


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def fetch_observations(start: datetime, end: datetime, fields: str = "core,basic,io,metadata", **filters) -> list[dict]:
    out, cursor = [], None
    while True:
        params = {"limit": 1000, "fields": fields, "fromStartTime": iso(start), "toStartTime": iso(end), **filters}
        if cursor:
            params["cursor"] = cursor
        page = _get("/api/public/v2/observations", params)
        out += page.get("data", [])
        cursor = (page.get("meta") or {}).get("cursor")
        if not cursor:
            return out


def fetch_only(column: str, ids: list[str] | None, start: datetime, end: datetime, **filters) -> list[dict]:
    """The observations whose `column` is one of `ids`, a few ids per request. None means all of them."""
    if ids is None:
        return fetch_observations(start, end, **filters)
    out = []
    for n in range(0, len(ids), 25):
        some = [{"type": "stringOptions", "column": column, "operator": "any of", "value": ids[n:n + 25]}]
        out += fetch_observations(start, end, filter=json.dumps(some), **filters)
    return out


def fetch_scores(start: datetime, end: datetime) -> dict[str, dict[str, float]]:
    """{trace_id: {score_name: mean}}. The metrics API returns at most 1000 rows, so busy windows are split."""
    totals: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0])   # sum and count, over all windows

    def window(a: datetime, b: datetime) -> None:
        q = {"view": "scores-numeric", "dimensions": [{"field": "name"}, {"field": "traceId"}],
             "metrics": [{"measure": "value", "aggregation": "avg"}, {"measure": "count", "aggregation": "count"}], "filters": [],
             "fromTimestamp": iso(a), "toTimestamp": iso(b),
             "orderBy": [{"field": "avg_value", "direction": "desc"}], "config": {"row_limit": 1000}}
        rows = _get("/api/public/v2/metrics", {"query": json.dumps(q)}).get("data", [])
        if len(rows) >= 1000:
            if (b - a) <= timedelta(seconds=2):   # the API's times are whole seconds
                raise SystemExit(f"More than 1000 scores within {iso(a)} to {iso(b)}, which is more than Langfuse "
                                 "returns, so some would be missing. Nothing was written.")
            mid = a + (b - a) / 2
            window(a, mid)
            window(mid, b)
            return
        for r in rows:
            if r.get("traceId"):
                n = int(r["count_count"])   # the API may send it as a string
                total = totals[r["traceId"], r["name"]]
                total[0] += float(r["avg_value"]) * n
                total[1] += n

    window(start, end)
    scores: dict[str, dict[str, float]] = defaultdict(dict)
    for (trace, name), (total, n) in totals.items():
        if n:
            scores[trace][name] = round(total / n, 3)
    return scores


def _load(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


def clip(value, limit: int):
    """Tool results go to the labeler as the agent saw them. Long ones are cut, and say so."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if len(text) <= limit:
        return value
    return text[:limit] + f" ...[cut {len(text) - limit} chars]"


def load_events(path: str | None) -> dict[str, list[dict]]:
    by: dict[str, list[dict]] = defaultdict(list)
    if path:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                e = json.loads(line)
                by[e["session_id"]].append(e)
    for evs in by.values():
        evs.sort(key=lambda e: e["ts"])
    return by


def parse_since(s: str | None) -> datetime:
    now = datetime.now(timezone.utc)
    if not s:
        return now - timedelta(days=30)
    m = re.fullmatch(r"(\d+)([dh])", s)
    if m:
        n = int(m.group(1))
        return now - (timedelta(days=n) if m.group(2) == "d" else timedelta(hours=n))
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def by_session(roots: list[dict]) -> dict[str, list[dict]]:
    sessions: dict[str, list[dict]] = defaultdict(list)
    for r in sorted(roots, key=lambda o: o["startTime"]):
        if r.get("sessionId"):
            sessions[r["sessionId"]].append(r)
    return sessions


def version_of(turns: list[dict], a: argparse.Namespace):
    return (turns[0].get("metadata") or {}).get(a.version_key) or turns[0].get("version")


def choose(found: dict[str, list[dict]], since: datetime, a: argparse.Namespace) -> list[str]:
    """Session ids to export, oldest first, from turns without their text."""
    ids = [sid for sid, turns in found.items()
           if datetime.fromisoformat(turns[-1]["startTime"].replace("Z", "+00:00")) >= since
           and (not a.agent_version or version_of(turns, a) == a.agent_version)]
    ids.sort(key=lambda sid: (found[sid][0]["startTime"], sid))
    if a.sample:
        keep = set(random.Random(a.seed).sample(ids, min(a.sample, len(ids))))
        return [sid for sid in ids if sid in keep]
    return ids[-a.limit:] if a.limit else ids


def build_sessions(a: argparse.Namespace) -> list[dict]:
    since = parse_since(a.since)
    end = datetime.now(timezone.utc) + timedelta(days=1)
    root_filter = {"isRootObservation": "true"}
    if a.turn_name:
        root_filter["name"] = a.turn_name
    start = since - LOOKBACK
    found = by_session(fetch_observations(start, end, fields="core,basic,metadata", **root_filter))
    chosen = choose(found, since, a)
    if not chosen:
        return []
    # Asking by id is quicker for a sample; for most of the window, reading straight through is.
    few = len(chosen) * 2 < len(found)
    whole = by_session(fetch_only("sessionId", chosen if few else None, start, end, **root_filter))
    traces = list(dict.fromkeys(r["traceId"] for sid in chosen for r in whole.get(sid, [])))
    tools = fetch_only("traceId", traces if few else None, start, end, type="TOOL")
    scores = fetch_scores(start, end)
    events = load_events(a.events)

    tools_by_trace: dict[str, list[dict]] = defaultdict(list)
    for t in sorted(tools, key=lambda o: o["startTime"]):
        tools_by_trace[t["traceId"]].append(t)

    sessions = []
    for sid in chosen:
        turns = whole.get(sid)
        if not turns:
            continue
        first = turns[0]
        out_turns = []
        for i, r in enumerate(turns):
            calls = [{"name": t["name"], "args": _load(t.get("input")), "result": clip(_load(t.get("output")), a.max_result_chars)}
                     for t in tools_by_trace.get(r["traceId"], [])]
            out_turns.append({"i": i, "user": _load(r.get("input")), "assistant": _load(r.get("output")),
                              "tool_calls": calls, "scores": scores.get(r["traceId"], {})})
        sessions.append({"session_id": sid, "user_id": first.get("userId"), "agent_version": version_of(turns, a),
                         "started_at": first["startTime"], "turns": out_turns, "events": events.get(sid, [])})
    return sessions


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--since", help="'7d', '12h' or an ISO date (default: 30d)")
    ap.add_argument("--limit", type=int, help="keep the N most recent sessions")
    ap.add_argument("--sample", type=int, help="a random sample of N sessions (same --seed, same sample)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--agent-version", help="keep one version only")
    ap.add_argument("--version-key", default="agent_version", help="trace metadata key that holds the version (falls back to the trace's version field)")
    ap.add_argument("--turn-name", help="name of the root observation for one turn, if your sessions have other root observations too")
    ap.add_argument("--events", help="JSONL of what the customer did outside the chat (see SKILL.md)")
    ap.add_argument("--max-result-chars", type=int, default=4000)
    a = ap.parse_args()

    sessions = build_sessions(a)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(sessions, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {len(sessions)} sessions -> {a.out}")


if __name__ == "__main__":
    main()
