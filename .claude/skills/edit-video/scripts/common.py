"""Shared helpers: workspace config, paths, audio envelopes, ffmpeg wrappers.

Every script takes the workspace dir (the `_edit/` folder init_workspace.py created) as its first argument.
config.json in the workspace is the single source of truth for format (W, H, fps) and the source clips.
"""
import json, os, site, subprocess, sys, unicodedata

import numpy as np

for _s in (sys.stdout, sys.stderr):   # Windows consoles default to cp1252; HyperFrames prints unicode
    try: _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass

def _maybe_help():
    """`python <script>.py -h` / `--help` prints that script's docstring and exits, for every script importing this."""
    import __main__
    if any(a in ("-h", "--help") for a in sys.argv[1:]) and getattr(__main__, "__doc__", None):
        print(__main__.__doc__.strip()); sys.exit(0)

_maybe_help()

def pick_gpu():
    """Pin CUDA to the least-busy GPU unless CUDA_VISIBLE_DEVICES is set: the display GPU can sit at 99% (a
    recorder, a game), which once made a transcription ~5x slower while a second GPU idled."""
    if "CUDA_VISIBLE_DEVICES" in os.environ: return
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10).stdout
        rows = [[int(v) for v in l.split(",")] for l in r.strip().splitlines()]
        if len(rows) > 1: os.environ["CUDA_VISIBLE_DEVICES"] = str(min(rows, key=lambda x: (x[1], x[2]))[0])
    except Exception: pass

def cuda_dlls():
    """faster-whisper (ctranslate2) on Windows needs the pip CUDA DLLs on the search path. No-op elsewhere."""
    pick_gpu()
    if os.name != "nt": return
    for sp in site.getsitepackages():
        for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin"):
            d = os.path.join(sp, sub)
            if os.path.isdir(d):
                os.add_dll_directory(d); os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]

def cuda_available():
    """True when CTranslate2 (faster-whisper's backend) can see a CUDA device. False on macOS, on machines without an
    NVIDIA GPU, and when the CUDA runtime libraries are missing."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() == 0: return False
    except Exception:
        return False
    import ctypes                    # a visible device is not enough: the model also loads cuBLAS at transcribe time
    cuda_dlls()
    for lib in (("cublas64_12.dll",) if os.name == "nt" else ("libcublas.so.12", "libcublas.so")):
        try: ctypes.CDLL(lib); return True
        except OSError: pass
    return False

def whisper_model(name="large-v3"):
    """A faster-whisper model on the GPU when one is usable (float16), else on the CPU (int8). The CPU path works
    everywhere but is several times slower: on a long recording pass --no-asr to cutpoints.py for a first look."""
    cuda_dlls()
    from faster_whisper import WhisperModel
    if cuda_available():
        try:
            return WhisperModel(name, device="cuda", compute_type="float16")
        except Exception as e:
            print("CUDA model load failed, using CPU int8:", str(e)[:160])
    return WhisperModel(name, device="cpu", compute_type="int8")

def asr_model(cfg, d, name="large-v3"):
    """The transcriber every script uses. Basic (default): local faster-whisper. Full (openrouter.py <ws> enable):
    the OpenRouter transcription model, same interface, nothing loaded on this machine's GPU."""
    if (cfg.get("openrouter") or {}).get("full"):
        from openrouter import Transcriber
        return Transcriber(d, cfg)
    return whisper_model(name)

FONT_DIRS = [os.path.join(os.environ.get("WINDIR", os.environ.get("SystemRoot", "")), "Fonts"), "/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
             os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"),
             os.path.expanduser("~/.local/share/fonts")]

def find_font(*names, bold=False):
    """First existing font file among `names` (file names or absolute paths), searched across the usual Windows, macOS
    and Linux font folders (recursively on Linux). Falls back to common system fonts; None if nothing is found.
    Set EDIT_VIDEO_FONT to force one file everywhere."""
    forced = os.environ.get("EDIT_VIDEO_FONT")
    if forced and os.path.exists(forced): return forced
    fallback = (["Inter-SemiBold.ttf", "Inter-Bold.ttf", "segoeuib.ttf", "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf",
                 "LiberationSans-Bold.ttf"] if bold else
                ["consola.ttf", "Menlo.ttc", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "arial.ttf", "Arial.ttf", "DejaVuSans.ttf"])
    for n in [x for x in names if x] + fallback:
        if os.path.isabs(n):
            if os.path.exists(n): return n
            continue
        for d in FONT_DIRS:
            f = os.path.join(d, n)
            if os.path.exists(f): return f
        for d in FONT_DIRS:
            if d.startswith("/usr") or d.startswith(os.path.expanduser("~/.")):
                for root, _, files in os.walk(d) if os.path.isdir(d) else ():
                    if n in files: return os.path.join(root, n)
    return None

def nvenc_ok():
    """True if ffmpeg can actually encode with NVENC here. Listed is not the same as usable (no GPU, an old driver,
    every session busy), so try one tiny encode."""
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1", "-c:v", "h264_nvenc",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=30)
        return r.returncode == 0
    except Exception:
        return False

def ws(argv=None):
    """Workspace path from argv[1] (or cwd) + its config."""
    argv = argv if argv is not None else sys.argv
    d = os.path.abspath(argv[1] if len(argv) > 1 else os.getcwd())
    cfg = json.load(open(os.path.join(d, "config.json"), encoding="utf-8"))
    return d, cfg

MAX_EXPAND = 1.2    # stacked layout: the face band may grow to full frame only if that upscales it by no more than this

def stacked(cfg):
    """Geometry of the stacked layout (config.json "layout": {"mode": "stacked", "w": 1080, "h": 1920,
    "face_side": "bottom"}), or None for an ordinary full-frame cut. The cut (cfg w x h) is the camera band at native
    size; the output canvas is layout w x h. The band sits at the bottom (or top), graphics fill the rest, captions
    sit on the graphics side of the seam so they never cover the face. split_wide.py writes the layout block."""
    L = cfg.get("layout")
    if not (isinstance(L, dict) and L.get("mode") == "stacked"): return None
    W, H = int(L.get("w", 1080)), int(L.get("h", 1920)); fw, fh = cfg["w"], cfg["h"]
    s = W / fw; bh = round(fh * s); side = L.get("face_side", "bottom")
    if bh >= H: raise ValueError(f"stacked layout: the camera band ({fw}x{fh}, {bh}px tall at {W} wide) leaves no room in {W}x{H}")
    band_y = H - bh if side == "bottom" else 0; seam = band_y if side == "bottom" else bh
    cap_h, gap = 130, 26
    cap_top = seam - gap - cap_h if side == "bottom" else seam + gap
    cover = max(W / fw, H / fh)
    return {"W": W, "H": H, "fw": fw, "fh": fh, "s": s, "bh": bh, "band_y": band_y, "seam": seam, "side": side,
            "cap_top": cap_top, "cap_h": cap_h, "cover": cover, "expand": cover <= L.get("max_upscale", MAX_EXPAND)}

def canvas(cfg):
    """(W, H) of the output picture: the cut's size, or the stacked layout's canvas."""
    G = stacked(cfg)
    return (G["W"], G["H"]) if G else (cfg["w"], cfg["h"])

def p(d, *parts):
    path = os.path.join(d, *parts); os.makedirs(os.path.dirname(path), exist_ok=True); return path

def load(d, *parts, default=None):
    path = os.path.join(d, *parts)
    if not os.path.exists(path): return default
    return json.load(open(path, encoding="utf-8"))

def save(obj, d, *parts):
    # write-then-rename: a crash mid-write (a power cut) once left words.json zero-filled
    out = p(d, *parts); tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, indent=1, ensure_ascii=False)
    os.replace(tmp, out)

def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode != 0: raise RuntimeError(f"{cmd[0]} failed: {r.stderr[-1500:]}")
    return r

def plain(text, keep="'"):
    """A word reduced to what is compared: lower case, letters and digits of any script, plus `keep`."""
    return "".join(c for c in text.lower() if c in keep or unicodedata.category(c)[0] in "LNM")

def srt(groups):
    """Caption groups [{s, e, text}] as an .srt file's text. Milliseconds are rounded once, over the whole time:
    rounding them apart from the seconds put 1.9996 s at 00:00:01,000."""
    def ts(t):
        ms = round(t * 1000)
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    return "\n".join(f"{i + 1}\n{ts(g['s'])} --> {ts(g['e'])}\n{g['text']}\n" for i, g in enumerate(groups))

def rotation(stream):
    """Degrees a player turns the picture by: phones record sideways and say so in metadata. ffmpeg turns it too."""
    side = [s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s]
    return round(float(side[0] if side else (stream.get("tags") or {}).get("rotate", 0))) % 360

def probe(path):
    """Size as SEEN (after the rotation in the metadata), fps, duration, and whether there is sound."""
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,width,height,r_frame_rate:stream_side_data=rotation:stream_tags=rotate:format=duration", "-of", "json", path])
    j = json.loads(r.stdout); v = next(s for s in j["streams"] if s["codec_type"] == "video")
    num, den = v["r_frame_rate"].split("/"); w, h = int(v["width"]), int(v["height"])
    if rotation(v) in (90, 270): w, h = h, w
    return {"w": w, "h": h, "fps": round(int(num) / int(den)), "dur": float(j["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in j["streams"])}

def wav(src, out, sr=48000):
    if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(src):
        run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", out])
    return out

HOP = 0.005  # 5 ms analysis hop: fine enough to place a cut inside a 1-frame window at 60 fps

def envelope(x, sr):
    """RMS level in dB, 20 ms window, 5 ms hop."""
    n = int(HOP * sr); win = int(0.02 * sr)
    fr = np.lib.stride_tricks.sliding_window_view(np.pad(x, (win // 2, win // 2)), win)[::n]
    # in blocks of rows: squaring every window at once needed ~107 MB per minute of audio
    ms = np.concatenate([(fr[i:i + 4096].astype(np.float64) ** 2).mean(axis=1) for i in range(0, len(fr), 4096)])
    return 20 * np.log10(np.sqrt(ms + 1e-12) + 1e-9)

def bands(x, sr):
    """Low band (100-900 Hz, voicing) and high band (2.5-8 kHz, fricatives) levels in dB on the 5 ms grid."""
    from scipy.signal import get_window
    nper = int(0.03 * sr); hop = int(HOP * sr); win = get_window("hann", nper); f = np.fft.rfftfreq(nper, 1 / sr)
    # the same numbers as scipy.signal.stft(x, sr, nperseg=nper, noverlap=nper - hop), a block of frames at a time and
    # keeping only the two sums: the full spectrogram of a long recording does not fit in memory
    y = np.pad(x, (nper // 2, nper // 2)); y = np.pad(y, (0, -(len(y) - nper) % hop))
    fr = np.lib.stride_tricks.sliding_window_view(y, nper)[::hop]; lows, highs = [], []
    for i in range(0, len(fr), 4096):
        P = np.abs(np.fft.rfft(fr[i:i + 4096] * win, axis=1) / win.sum()) ** 2
        lows.append(P[:, (f >= 100) & (f <= 900)].sum(axis=1)); highs.append(P[:, (f >= 2500) & (f <= 8000)].sum(axis=1))
    t = np.arange(len(fr)) * hop / sr
    return t, 10 * np.log10(np.concatenate(lows) + 1e-12), 10 * np.log10(np.concatenate(highs) + 1e-12)

def read_wav(path):
    import soundfile as sf
    x, sr = sf.read(path)
    if x.ndim > 1: x = x.mean(axis=1)
    return x, sr

def q(t, fps):
    """Snap a time to the frame grid."""
    return round(t * fps) / fps
