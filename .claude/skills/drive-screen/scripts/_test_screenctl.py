#!/usr/bin/env python3
"""Tests that need no screen, no focus, and no permission grants.

These cover the parts that were wrong or unproven after the first end-to-end run:
image introspection, the coordinate arithmetic that turns a screenshot pixel into
a click, transcript interpretation, and whether all three platform backends
actually expose the same API. The last one matters most, because two of those
three backends have never executed a line on this machine and a missing function
is the failure that looks like a crash on someone else's laptop.

  python _test_screenctl.py
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import os
import pathlib
import platform
import struct
import subprocess
import sys
import tempfile
import types
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import screenctl as sc          # noqa: E402
import session_watch as sw      # noqa: E402

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, got, want) -> None:
    global CHECKS
    CHECKS += 1
    if got != want:
        FAILURES.append(f"{name}: got {got!r}, wanted {want!r}")


def truthy(name: str, got) -> None:
    global CHECKS
    CHECKS += 1
    if not got:
        FAILURES.append(f"{name}: expected truthy, got {got!r}")


# --------------------------------------------------------------------------
# PNG introspection
# --------------------------------------------------------------------------

def make_png(path: str, w: int, h: int, solid: bool) -> None:
    """Write a real PNG: one flat colour, or noisy rows."""
    rows = bytearray()
    for y in range(h):
        rows.append(0)                                   # filter byte
        for x in range(w):
            v = 128 if solid else (x * 7 + y * 13) % 251
            rows += bytes((v, (v * 3) % 256, (v * 5) % 256))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", ihdr))
        f.write(chunk(b"IDAT", zlib.compress(bytes(rows), 6)))
        f.write(chunk(b"IEND", b""))


tmp = tempfile.mkdtemp()
solid, noisy = f"{tmp}/solid.png", f"{tmp}/noisy.png"
make_png(solid, 200, 120, solid=True)
make_png(noisy, 200, 120, solid=False)

check("png_size reads IHDR", sc.png_size(solid), (200, 120))
check("png_size on a non-PNG", sc.png_size(__file__), (0, 0))

# The whole reason this exists: on macOS a missing Screen Recording grant returns
# a black image with a zero exit code. It has to fire on a flat image and must not
# fire on a real screen, or it either misses the failure or cries wolf every shot.
check("blank detector fires on a flat image", sc.looks_blank(solid), True)
check("blank detector ignores real content", sc.looks_blank(noisy), False)
check("blank detector survives a non-PNG", sc.looks_blank(__file__), False)


# --------------------------------------------------------------------------
# Coordinate arithmetic: the mapping a caller performs from `shot` output
# --------------------------------------------------------------------------

def to_screen(origin: int, px: float, scale: float) -> int:
    return round(origin + px / scale)


# A window on the primary monitor, captured at native size.
check("native scale, primary monitor", to_screen(0, 640, 1.0), 640)
# The real case from the live run: second monitor, downscaled capture.
check("downscaled, second monitor", to_screen(1922, 70, 0.6674), 2027)
# A monitor to the LEFT of primary has negative coordinates. Untested live, and
# the arithmetic has to keep working through zero rather than clamping.
check("negative-origin monitor", to_screen(-1920, 100, 1.0), -1820)
check("negative origin, downscaled", to_screen(-1920, 640, 0.5), -640)
check("negative origin, crossing zero", to_screen(-100, 400, 1.0), 300)
# Retina: an 800-point window yields a 1600px image, so scale is 2.0 and a click
# at image pixel 1000 is point 500.
check("retina 2x maps back to points", to_screen(0, 1000, 2.0), 500)

# Minimized windows park at -32000 on Windows and must be flagged, not treated as
# a real target, or a click computed from that geometry goes nowhere.
truthy("minimized flagged", sc.Win("1", "t", -32000, -32000, 160, 28).minimized)
check("negative-monitor window is not 'minimized'",
      sc.Win("1", "t", -1920, -8, 1936, 1048).minimized, False)


# --------------------------------------------------------------------------
# Transcript interpretation, replayed over every real transcript on this machine
# --------------------------------------------------------------------------

def rec(t, blocks=None, sub=None):
    d = {"type": t}
    if sub:
        d["subtype"] = sub
    if blocks is not None:
        d["message"] = {"content": blocks}
    return d


done = [rec("user", [{"type": "text", "text": "hi"}]),
        rec("assistant", [{"type": "text", "text": "ok"}]),
        rec("system", sub="turn_duration")]
open_turn = done + [rec("user", [{"type": "text", "text": "do a thing"}])]
tool_round = done + [
    rec("assistant", [{"type": "tool_use", "id": "x", "name": "Bash",
                       "input": {"command": "ls"}}]),
    rec("user", [{"type": "tool_result", "tool_use_id": "x"}]),
    rec("system", sub="turn_duration")]

check("closed turn is not in flight", sw.turn_in_flight(done), False)
check("new prompt opens the turn", sw.turn_in_flight(open_turn), True)
check("a tool_result is not a new prompt", sw.turn_in_flight(tool_round), False)
check("empty transcript is not in flight", sw.turn_in_flight([]), False)
check("junk records do not crash it",
      sw.turn_in_flight([{"nope": 1}, rec("assistant")]), False)

# Path mangling: every non-alphanumeric becomes a hyphen. Getting this wrong means
# the directory is never found and the error blames the wrong thing.
#
# mangle() resolves the path first, and resolve() is platform-specific: on POSIX a
# Windows path like C:\Users\me is RELATIVE (no leading slash), so it gets the
# current directory prepended and the expected value never matches. That is not a
# bug in mangle(), because real paths on POSIX are POSIX paths. So the exact
# Windows case runs only on Windows, and POSIX gets its own exact case using an
# absolute path under / that no symlink will rewrite.
if os.name == "nt":
    check("drive letter and separators", sw.mangle(r"C:\Users\me\proj"), "C--Users-me-proj")
    truthy("spaces and parens survive", "-" in sw.mangle(r"C:\Users\me\my proj (v2)"))
else:
    print("skipped: Windows drive-letter mangle cases (os.name != 'nt')")
    check("posix separators become hyphens",
          sw.mangle("/nonexistent-screenctl-test/me/proj"),
          "-nonexistent-screenctl-test-me-proj")
    truthy("spaces and parens survive",
           "-" in sw.mangle("/nonexistent-screenctl-test/me/my proj (v2)"))
# Platform-independent: whatever resolve() prepends, nothing but [A-Za-z0-9-] may remain.
check("no non-alphanumerics remain",
      any(not (c.isalnum() or c == "-") for c in sw.mangle(r"C:\a b.c(d)\e")), False)
check("no non-alphanumerics remain (posix)",
      any(not (c.isalnum() or c == "-") for c in sw.mangle("/a b.c(d)/e")), False)

# Replay against real transcripts: the point is that nothing crashes on shapes I
# did not anticipate, and that a transcript ending in a completed turn is never
# reported as open.
# No transcripts (a fresh machine, CI, a container) is a skip, not a failure: the
# loop below runs zero times and the fixed cases above still decide the result.
root = pathlib.Path.home() / ".claude" / "projects"


def _mtime(q: pathlib.Path) -> float:
    """A file's modification time, or 0.0 if it vanished mid-listing."""
    try:
        return q.stat().st_mtime
    except OSError:          # a session can delete or rotate its file mid-glob
        return 0.0


files = (sorted(root.glob("*/*.jsonl"), key=_mtime)[-40:] if root.is_dir() else [])
replayed = closed_ok = 0
for f in files:
    try:
        recs = sw.records(f)
    except Exception as e:                                  # pragma: no cover
        FAILURES.append(f"records() crashed on {f.name}: {e}")
        continue
    if not recs:
        continue
    replayed += 1
    try:
        in_flight = sw.turn_in_flight(recs)
        sw.pending_tool_details(recs)
        sw.assistant_texts(recs)
        sw.tool_reads(recs, 0)
    except Exception as e:                                  # pragma: no cover
        FAILURES.append(f"parsing crashed on {f.name}: {e}")
        continue
    # The invariant that matters: if a turn completed AFTER the newest user
    # prompt, the turn is closed. This is the exact judgement that was wrong
    # before, when a quiet transcript was read as finished while a permission
    # prompt sat on screen.
    ends = sw.turn_ends(recs)
    last_prompt = max(
        (i for i, d in enumerate(recs)
         if d.get("type") == "user"
         and not any(isinstance(c, dict) and c.get("type") == "tool_result"
                     for c in sw._content(d))),
        default=-1)
    if ends and last_prompt >= 0 and ends[-1] > last_prompt:
        CHECKS += 1
        if in_flight:
            FAILURES.append(f"{f.name}: a turn completed after the last prompt "
                            f"but it reads as in flight")
        else:
            closed_ok += 1

print(f"replayed {replayed} real transcripts "
      f"({closed_ok} with a completed final turn, all read as closed)"
      + ("" if files else "  [none found under ~/.claude/projects: replay skipped]"))


# --------------------------------------------------------------------------
# Key tables
# --------------------------------------------------------------------------

if sc.OS == "Windows":
    for name in ("enter", "esc", "tab", "backtick", "pagedown", "f5", "ctrl", "shift"):
        truthy(f"key name {name!r} is mapped", name in sc.VK)
    # Letters and digits map through ord(); punctuation must be named instead,
    # because a bare '`' has no virtual key code and a backtick inside double
    # quotes is command substitution in most shells.
    check("backtick is VK_OEM_3", sc.VK["backtick"], 0xC0)

    # wScan is 16 bits and carries a UTF-16 code unit. Passing a code point
    # straight in truncates every astral character: a rocket (U+1F680) arrived
    # as U+F680, a private-use glyph, with no error. BMP characters have one
    # unit and always worked, which is why it went unnoticed.
    check("BMP character is one unit", sc._utf16_units("é"), [0xE9])
    check("CJK is one unit", sc._utf16_units("日"), [0x65E5])
    check("astral character is a surrogate PAIR", sc._utf16_units("🚀"),
          [0xD83D, 0xDE80])
    for u in sc._utf16_units("🚀") + sc._utf16_units("★"):
        CHECKS += 1
        if not 0 <= u <= 0xFFFF:
            FAILURES.append(f"code unit {u:#x} does not fit in a 16-bit wScan")


# --------------------------------------------------------------------------
# All three backends must expose the same API
# --------------------------------------------------------------------------
# Only one platform branch executes at import, so the other two are invisible to
# every test above. This reads the source instead and asserts each branch defines
# the same names. It cannot prove macOS or Linux behave correctly, but it does
# catch the failure that would otherwise surface as a crash on a stranger's
# laptop: a function that simply is not there.

REQUIRED = {"list_windows", "foreground_id", "same_window", "raise_window",
            "unlock_foreground", "type_text", "send_chord", "move_click",
            "scroll", "get_clipboard", "set_clipboard", "capture"}

src = pathlib.Path(sc.__file__).read_text(encoding="utf-8")
tree = ast.parse(src)

branches: dict[str, set[str]] = {}
for node in ast.walk(tree):
    if not isinstance(node, ast.If):
        continue
    for label, body in (("primary", node.body), ("else", node.orelse)):
        names = {n.name for n in body if isinstance(n, ast.FunctionDef)}
        if REQUIRED & names:
            branches[f"{label}:{id(node)}"] = names

truthy("found the platform branches", len(branches) >= 3)
for label, names in branches.items():
    missing = REQUIRED - names
    check(f"backend {label.split(':')[0]} defines the full API", sorted(missing), [])

truthy("every backend defines PASTE_CHORD", src.count("PASTE_CHORD = ") >= 3)


# --------------------------------------------------------------------------
# Input that the operating system refuses, and the borrowed clipboard
# --------------------------------------------------------------------------
# The macOS and Linux branches are loaded with their platform forced and every
# external command faked. That proves which command is sent and what happens when it
# fails. It does not prove a real Mac accepts it.

def load(system: str):
    """screenctl as it would import on `system`, whatever machine this is."""
    real = platform.system
    platform.system = lambda: system
    try:
        spec = importlib.util.spec_from_file_location(f"screenctl_{system}", sc.__file__)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod          # @dataclass looks its module up here
        spec.loader.exec_module(mod)
    finally:
        platform.system = real
    mod.log = lambda msg: None
    mod.need = lambda binary, install: binary
    mod.time = types.SimpleNamespace(sleep=lambda s: None)
    return mod


def outcome(fn, *args) -> tuple[int, str]:
    """(exit code, what it printed). 0 when it returned normally."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            fn(*args)
            code = 0
        except SystemExit as e:
            code = int(e.code or 0)
    return code, buf.getvalue()


def fake_run(calls, code=0, out="", err=""):
    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, code, out, err)
    return run


mac, lin = load("Darwin"), load("Linux")

# Keys that produce no character must go by key code. `keystroke` takes text only.
for name, code in (("escape", 53), ("esc", 53), ("up", 126), ("down", 125), ("home", 115),
                   ("end", 119), ("pagedown", 121), ("f5", 96), ("enter", 36), ("tab", 48)):
    calls: list = []
    mac.run = fake_run(calls)
    check(f"macOS {name} exits 0", outcome(mac.send_chord, name)[0], 0)
    truthy(f"macOS {name} is key code {code}", calls and f"to key code {code}" in calls[-1][-1])
calls = []
mac.run = fake_run(calls)
outcome(mac.send_chord, "cmd+shift+p")
truthy("macOS letters still use keystroke with modifiers",
       'keystroke "p" using {command down, shift down}' in calls[-1][-1])
calls.clear()
check("macOS refuses a key name it does not know", outcome(mac.send_chord, "hoome")[0], 1)
check("and sends nothing", calls, [])

# A refused send is a failure, on every action that sends.
mac.run = fake_run([], 1, "", "System Events got an error: not allowed to send keystrokes")
lin.run = fake_run([], 1, "", "Can't open display")
W = mac.Win("Code@7", "t", 0, 0, 10, 10)
for label, fn, args in (
        ("macOS key", mac.send_chord, ("enter",)), ("macOS type", mac.type_text, ("hi",)),
        ("macOS click", mac.move_click, (1, 1)), ("Linux key", lin.send_chord, ("enter",)),
        ("Linux type", lin.type_text, ("s3cret",)), ("Linux click", lin.move_click, (1, 1)),
        ("Linux scroll", lin.scroll, (W, 1))):
    code, said = outcome(fn, *args)
    check(f"{label}: a refused send exits 1", code, 1)
    truthy(f"{label}: and says SEND_FAILED", "SEND_FAILED" in said)
    truthy(f"{label}: without repeating the text", "s3cret" not in said)
lin.run = fake_run([], 0, "", "(symbol) No such key name 'hoome'. Ignoring it.")
check("Linux refuses a key name xdotool ignores", outcome(lin.send_chord, "hoome")[0], 1)

# Two windows of one app: the handle survives a change of order, and the frontmost
# WINDOW is compared, not just the application that owns it.
sep = "\x01"
listing = "\n".join([sep.join(["Code@7", "a - Code", "0", "0", "800", "600", "1"]),
                     sep.join(["Code@9", "b - Code", "50", "50", "800", "600", "0"])])
mac.run = fake_run([], 0, listing)
wins = {w.id: w for w in mac.list_windows()}
check("macOS handles come from the window server", sorted(wins), ["Code@7", "Code@9"])
target = wins.get("Code@7", W)
calls = []
mac.run = fake_run(calls)
mac.raise_window(target)
truthy("macOS raises the window at its current place in the order",
       "of window 2" in calls[-1][-1])
for front, want in (("Code\n0,0,800,600\na - Code", True),
                    ("Code\n50,50,800,600\nb - Code", False),
                    ("Code\n0,0,800,600\na (unsaved) - Code", True),
                    ("Mail\n0,0,800,600\na - Code", False)):
    mac.run = fake_run([], 0, front + "\n")
    check(f"macOS same_window with {front!r} in front", mac.same_window(target), want)


# A picture on the clipboard is not text, however readily xclip prints its bytes.
lin._clip = lambda: "xclip"
lin.run_utf8 = lambda cmd, **kw: "\ufffdPNG"
lin.run = fake_run([], 0, "TARGETS\nimage/png\n")
check("Linux: a copied picture reads as no text", lin.get_clipboard(), "")
lin.run = fake_run([], 0, "TARGETS\nUTF8_STRING\n")
check("Linux: copied text is read", lin.get_clipboard(), "\ufffdPNG")


def paste_with(board: str, focus_ok=True, still_there=True, chord_ok=True) -> tuple:
    """Run `paste` against an in-memory clipboard. Returns (code, said, board, order)."""
    m, state, order = load("Linux"), {"board": board}, []

    def focus(title, settle=0.45, wid=None):
        order.append("focus")
        return W if focus_ok else m.die("FOCUS_FAILED", "no")

    def put(text):
        order.append("set")
        state["board"] = text

    def chord(keys):
        order.append("chord")
        if not chord_ok:
            m.die("SEND_FAILED", "no")

    m.focus, m.set_clipboard, m.send_chord = focus, put, chord
    m.get_clipboard = lambda: state["board"]
    m.same_window = lambda w: still_there
    code, said = outcome(m.act_paste, types.SimpleNamespace(
        title="t", id=None, file=None, text="payload", keep_clipboard=False))
    return code, said, state["board"], order


code, said, board, order = paste_with("mine", focus_ok=False)
check("paste with no focus exits 1", code, 1)
check("paste with no focus never touches the clipboard", (board, "set" in order), ("mine", False))
code, said, board, order = paste_with("mine")
check("paste restores the user's text", (code, board), (0, "mine"))
truthy("and says so", "CLIPBOARD_RESTORED" in said)
code, said, board, order = paste_with("mine", chord_ok=False)
check("a failed paste still restores", (code, board), (1, "mine"))
code, said, board, order = paste_with("mine", still_there=False)
check("focus lost while preparing: nothing pasted, clipboard restored",
      (code, board, "chord" in order), (1, "mine", False))
code, said, board, order = paste_with("")
check("a clipboard with no text is cleared", (code, board), (0, ""))
truthy("and is not reported as restored",
       "CLIPBOARD_NOT_RESTORED" in said and "CLIPBOARD_RESTORED\n" not in said)


# --------------------------------------------------------------------------

if FAILURES:
    print(f"\nFAILED {len(FAILURES)} of {CHECKS}:")
    for f in FAILURES:
        print("  " + f)
    sys.exit(1)
print(f"all {CHECKS} checks passed")
