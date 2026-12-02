#!/usr/bin/env python3
"""
YT-DLP DECK — a warm synth hacker interface for yt-dlp
======================================================
Single-file Tkinter app. No dependencies beyond Python + yt-dlp.

Run:      python ytdlp_deck.py
Needs:    yt-dlp on PATH  (pip install yt-dlp)
          ffmpeg recommended for merging/audio extraction
"""

import hashlib
import json
import os
import re
import sys
import shutil
import subprocess
import threading
import queue as thread_queue
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from datetime import datetime
from urllib.parse import parse_qs, urlparse

# ----------------------------------------------------------------------------
# PALETTE — warm synth hacker
# ----------------------------------------------------------------------------
BG        = "#160f0c"   # deep warm black
BG_PANEL  = "#211510"   # panel brown-black
BG_FIELD  = "#2b1a12"   # input fields
BG_RAISED = "#332015"   # hover / raised
AMBER     = "#ffb454"   # primary accent
EMBER     = "#ff7847"   # secondary accent (hot ember)
MAGENTA   = "#ff3d81"   # synth pop accent
CREAM     = "#f5dfb8"   # main text
DIM       = "#a07850"   # dim text
DIMMER    = "#6b4c34"   # borders / very dim
GREEN     = "#c8f560"   # success
RED       = "#ff5252"   # error

FONT_MONO   = ("Consolas", 10)
FONT_MONO_S = ("Consolas", 9)
FONT_MONO_B = ("Consolas", 10, "bold")
FONT_TITLE  = ("Consolas", 16, "bold")

FORMAT_PRESETS = {
    "▸ best video+audio (mp4)": ["-f", "bv*+ba/b", "--merge-output-format", "mp4"],
    "▸ best video+audio (any container)": ["-f", "bv*+ba/b"],
    "▸ 1080p max": ["-f", "bv*[height<=1080]+ba/b[height<=1080]", "--merge-output-format", "mp4"],
    "▸ 720p max": ["-f", "bv*[height<=720]+ba/b[height<=720]", "--merge-output-format", "mp4"],
    "▸ audio only (mp3)": ["-x", "--audio-format", "mp3"],
    "▸ audio only (m4a)": ["-x", "--audio-format", "m4a"],
    "▸ audio only (best/opus)": ["-x"],
}

IS_WINDOWS = sys.platform.startswith("win")


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


# matches yt-dlp progress lines like:
#   [download]  45.5% of ~ 10.00MiB at 5.00MiB/s ETA 00:01 (frag 3/120)
DL_RE = re.compile(
    r"\[download\]\s+([\d.]+)%"
    r"(?:\s+of\s+~?\s*([\d.]+\s*[KMGT]?i?B))?"
    r"(?:\s+at\s+([\d.]+\s*[KMGT]?i?B)/s)?"
    r"(?:\s+ETA\s+([\d:]+))?")

RATE_UNITS = {"B": 1, "KB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2,
              "GB": 1000**3, "GiB": 1024**3, "TB": 1000**4, "TiB": 1024**4}


def rate_to_bytes(txt):
    m = re.match(r"([\d.]+)\s*([KMGT]?i?B)", txt or "")
    if not m:
        return 0.0
    return float(m.group(1)) * RATE_UNITS.get(m.group(2), 1)


def canonical_url(url, allow_playlists):
    """Normalize YouTube URLs so the same content can't queue twice.
    Every video link copied from a playlist carries &list=..., and with
    playlists allowed each one expands to the ENTIRE playlist — queue two
    of them and you download every entry twice. Canonicalizing collapses
    them all to one playlist URL (or strips the list junk when playlists
    are off)."""
    try:
        p = urlparse(url)
    except Exception:
        return url
    host = p.netloc.lower()
    if not ("youtube.com" in host or "youtu.be" in host):
        return url
    qs = parse_qs(p.query)
    listid = qs.get("list", [None])[0]
    if "youtu.be" in host:
        vid = p.path.lstrip("/").split("/")[0] or None
    else:
        vid = qs.get("v", [None])[0]
        if not vid:
            m = re.match(r"^/(?:shorts|live|embed)/([A-Za-z0-9_-]{5,})", p.path)
            vid = m.group(1) if m else None
    if listid and (allow_playlists or "/playlist" in p.path):
        return f"https://www.youtube.com/playlist?list={listid}"
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return url


# ---------------------------------------------------------------------------
# duplicate detection helpers
# ---------------------------------------------------------------------------
VIDEO_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{8,})\]")

DUPE_COLORS = ["#ff3d81", "#ffb454", "#7ee0ff", "#c8f560", "#ff7847", "#d6a2ff"]

MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".m4v", ".ts",
              ".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".aac"}

SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0


def probe_media(path):
    """Return {'dur': seconds, 'video': bool} via ffprobe, or None."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
            creationflags=SUBPROC_FLAGS)
        import json
        data = json.loads(r.stdout or "{}")
        dur = float(data.get("format", {}).get("duration", 0) or 0)
        has_video = any(s.get("codec_type") == "video"
                        for s in data.get("streams", []))
        return {"dur": dur, "video": has_video} if dur > 0 else None
    except Exception:
        return None


def frame_hashes(path, dur,
                 points=(0.11, 0.22, 0.33, 0.44, 0.56, 0.67, 0.78, 0.89)):
    """Perceptual hash of frames at fixed fractions of the runtime:
    each frame downscaled to 16x16 grayscale -> [256-bit average hash,
    std-dev]. The std-dev lets the matcher throw away black / flat /
    static frames, which otherwise 'match' everything and cause endless
    false dupe pairs. Resolution/bitrate/container independent."""
    hashes = []
    for frac in points:
        try:
            r = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{dur * frac:.2f}",
                 "-i", path, "-frames:v", "1",
                 "-vf", "scale=16:16", "-pix_fmt", "gray",
                 "-f", "rawvideo", "-"],
                capture_output=True, timeout=60, creationflags=SUBPROC_FLAGS)
            buf = r.stdout[:256]
            if len(buf) < 256:
                hashes.append(None)
                continue
            avg = sum(buf) / 256
            std = (sum((x - avg) ** 2 for x in buf) / 256) ** 0.5
            bits = 0
            for b in buf:
                bits = (bits << 1) | (1 if b > avg else 0)
            hashes.append([bits, std])
        except Exception:
            hashes.append(None)
    return hashes


if hasattr(int, "bit_count"):           # Python 3.10+
    def _popcount(x):
        return x.bit_count()
else:
    def _popcount(x):
        return bin(x).count("1")


def phash_match(h1, h2, max_dist=40, min_std=10.0, min_informative=3):
    """True if the frame-hash sets look like the same footage.
    Strict on purpose (false dupes are worse than missed ones):
      - flat/black/static frames (low std-dev) carry no evidence and are
        skipped entirely — they match everything
      - ANY informative frame that differs vetoes the match
      - at least 3 informative matching frames (of 8) required to say yes
    """
    informative = 0
    for a, b in zip(h1 or [], h2 or []):
        if not a or not b:
            continue
        ba, sa = a
        bb, sb = b
        if sa < min_std or sb < min_std:
            continue
        if _popcount(ba ^ bb) > max_dist:
            return False
        informative += 1
    return informative >= min_informative


SCAN_WORKERS = min(12, max(4, (os.cpu_count() or 4)))
CACHE_FILE = os.path.join(os.path.expanduser("~"), ".ytdlp_deck_cache.json")
CACHE_MAX_ENTRIES = 30000


def cache_key(path, size, mtime):
    return f"{path}|{size}|{int(mtime)}"


def send_to_trash(path):
    """Recoverable delete. Windows: real Recycle Bin (undoable via
    Explorer). Elsewhere: a _DECK_TRASH folder next to the file."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND),
                        ("wFunc", ctypes.c_uint),
                        ("pFrom", ctypes.c_wchar_p),
                        ("pTo", ctypes.c_wchar_p),
                        ("fFlags", ctypes.c_ushort),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", ctypes.c_wchar_p)]

        FO_DELETE = 3
        FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT = 0x40, 0x10, 0x4
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = os.path.abspath(path) + "\0"   # double-null terminated
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0:
            raise OSError(f"Recycle Bin refused the file (code {res})")
    else:
        trash = os.path.join(os.path.dirname(path), "_DECK_TRASH")
        os.makedirs(trash, exist_ok=True)
        dest = os.path.join(trash, os.path.basename(path))
        stem, ext = os.path.splitext(dest)
        i = 1
        while os.path.exists(dest):
            dest = f"{stem} ({i}){ext}"
            i += 1
        shutil.move(path, dest)


def quick_hash(path, size):
    """Cheap content signature: first+last 64KB. Full-file hash not needed
    for a visual dupe marker — collisions here are astronomically unlikely."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(65536))
        if size > 131072:
            f.seek(-65536, 2)
            h.update(f.read(65536))
    return h.hexdigest()


def find_dupe_groups(files, media=None, ignored=None):
    """files: list of (name, path, size).
    media (optional): {name: {'dur': s, 'video': bool, 'phash': [ints]}}
    Returns {name: (group_index, confident)} for every file in a dupe group.

    Evidence that links two files (confident):
      - same yt-dlp video id tag  [xxxxxxxxxxx]  in the filename — this is
        an extracted VIDEO ID, not a name comparison; two different videos
        can never share one
      - byte-identical content (same size + same head/tail hash)
      - CONTENT MATCH: same duration AND matching perceptual frame hashes —
        catches the same video at different resolutions under unrelated names
    Tentative evidence (marked ≈ instead of ⧉):
      - two audio-only files with near-identical duration (no frames to compare)
    NOTE: filename/title similarity is deliberately NOT evidence. Two files
    with identical titles but different footage must never be linked.
    """
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    ignored = ignored or set()

    def blocked(a, b):
        """User pressed ✕ NOT DUPES on this pair — never link them again."""
        return frozenset((a, b)) in ignored

    confident_edges = []   # (a, b) pairs with strong evidence
    keymap = {}

    def add_key(key, name):
        if key in keymap:
            if blocked(keymap[key], name):
                return
            confident_edges.append((keymap[key], name))
            union(keymap[key], name)
        else:
            keymap[key] = name
            find(name)

    by_size = {}
    for name, path, size in files:
        stem = os.path.splitext(name)[0]
        m = VIDEO_ID_RE.search(stem)
        if m:
            add_key(("id", m.group(1)), name)
        by_size.setdefault(size, []).append((name, path))
    # byte-identical pass (only same-size files are candidates)
    for size, group in by_size.items():
        if len(group) < 2 or size == 0:
            continue
        for name, path in group:
            try:
                add_key(("hash", size, quick_hash(path, size)), name)
            except OSError:
                continue
    # content pass: duration clustering + perceptual frame comparison
    if media:
        items = sorted(((n, media[n]) for n, _, _ in files
                        if media.get(n) and media[n].get("dur")),
                       key=lambda x: x[1]["dur"])
        for i in range(len(items)):
            a, ma = items[i]
            tol = max(1.5, 0.01 * ma["dur"])
            for j in range(i + 1, len(items)):
                b, mb = items[j]
                if mb["dur"] - ma["dur"] > tol:
                    break
                if blocked(a, b):
                    continue
                if ma["video"] and mb["video"]:
                    if phash_match(ma.get("phash"), mb.get("phash")):
                        confident_edges.append((a, b))
                        union(a, b)
                elif not ma["video"] and not mb["video"]:
                    if abs(mb["dur"] - ma["dur"]) <= 0.3:
                        union(a, b)   # tentative — no confident edge recorded
    # keep only real groups (2+ members), number them in name order.
    # PAIRS ONLY: if 3+ files land in one group, mark just the two largest —
    # the leftovers get picked up by the next refresh once the pair is dealt
    # with. Keeps every dupe decision a simple A-vs-B call.
    sizes = {name: size for name, _, size in files}
    members = {}
    for name, _, _ in files:
        if name in parent:
            members.setdefault(find(name), []).append(name)
    confident_roots = {find(a) for a, b in confident_edges}
    result = {}
    gi = 0
    for root in sorted(members, key=lambda r: min(members[r]).lower()):
        names = members[root]
        if len(names) < 2:
            continue
        pair = sorted(names, key=lambda n: (-sizes.get(n, 0), n.lower()))[:2]
        conf = root in confident_roots
        for n in pair:
            result[n] = (gi, conf)
        gi += 1
    return result


class YtdlpDeck(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("YT-DLP DECK // warm.synth.hacker")
        self.geometry("1120x780")
        self.minsize(920, 640)
        self.configure(bg=BG)

        self.workdir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Downloads"))
        self.format_choice = tk.StringVar(value=list(FORMAT_PRESETS)[0])
        self.playlist_mode = tk.BooleanVar(value=False)
        self.embed_thumb = tk.BooleanVar(value=False)
        self.parallel_jobs = tk.StringVar(value="1")
        self.mark_dupes = tk.BooleanVar(value=False)
        self.last_dupes = None       # results of the most recent dupe scan
        self.relabel_template = tk.StringVar(value="Summer Vacation #[increment]")
        self.relabel_start = tk.StringVar(value="1")
        self.relabel_pad = tk.StringVar(value="0")
        self.relabel_order = tk.StringVar(value="name")

        self.job_queue = []          # list of dicts: {url, status, iid}
        self.worker = None
        self.jobs_lock = threading.Lock()
        self.procs = {}              # iid -> Popen of running jobs
        self.procs_lock = threading.Lock()
        self.stop_requested = False
        self.updating = False
        self.job_speeds = {}         # iid -> bytes/s of currently running jobs
        self.media_cache = self._load_cache()  # "path|size|mtime" -> media info
        self.cache_lock = threading.Lock()     # guards cache file writes
        self.scan_token = 0          # invalidates stale dupe scans
        self.ui_queue = thread_queue.Queue()

        self._build_styles()
        self._build_ui()
        self._refresh_files()
        self._check_ytdlp()
        self.after(80, self._drain_ui_queue)

    # ------------------------------------------------------------------ styles
    def _build_styles(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Deck.Treeview",
                    background=BG_PANEL, fieldbackground=BG_PANEL,
                    foreground=CREAM, font=FONT_MONO_S, rowheight=22,
                    borderwidth=0)
        s.configure("Deck.Treeview.Heading",
                    background=BG_RAISED, foreground=AMBER,
                    font=FONT_MONO_S, borderwidth=0, relief="flat")
        s.map("Deck.Treeview",
              background=[("selected", DIMMER)],
              foreground=[("selected", CREAM)])
        s.map("Deck.Treeview.Heading", background=[("active", BG_RAISED)])
        s.configure("Deck.Vertical.TScrollbar",
                    background=BG_RAISED, troughcolor=BG,
                    borderwidth=0, arrowcolor=AMBER)
        s.map("Deck.Vertical.TScrollbar", background=[("active", DIMMER)])
        s.configure("Deck.TCombobox",
                    fieldbackground=BG_FIELD, background=BG_RAISED,
                    foreground=CREAM, arrowcolor=AMBER,
                    borderwidth=1, selectbackground=BG_FIELD,
                    selectforeground=AMBER, bordercolor=DIMMER,
                    lightcolor=BG_FIELD, darkcolor=BG_FIELD)
        s.map("Deck.TCombobox",
              fieldbackground=[("readonly", BG_FIELD), ("disabled", BG_PANEL)],
              foreground=[("readonly", CREAM)],
              selectbackground=[("readonly", BG_FIELD)],
              selectforeground=[("readonly", AMBER)],
              background=[("readonly", BG_RAISED), ("active", DIMMER)])
        self.option_add("*TCombobox*Listbox.background", BG_FIELD)
        self.option_add("*TCombobox*Listbox.foreground", CREAM)
        self.option_add("*TCombobox*Listbox.selectBackground", DIMMER)
        self.option_add("*TCombobox*Listbox.selectForeground", AMBER)
        self.option_add("*TCombobox*Listbox.font", FONT_MONO_S)

    # ---------------------------------------------------------------- widgets
    def _neon_button(self, parent, text, command, color=AMBER, big=False):
        b = tk.Button(parent, text=text, command=command,
                      font=FONT_MONO_B if big else FONT_MONO_S,
                      bg=BG_PANEL, fg=color,
                      activebackground=color, activeforeground=BG,
                      relief="flat", bd=0, cursor="hand2",
                      highlightthickness=1,
                      highlightbackground=color, highlightcolor=color,
                      padx=14 if big else 10, pady=7 if big else 4)
        b.bind("<Enter>", lambda e: b.config(bg=BG_RAISED))
        b.bind("<Leave>", lambda e: b.config(bg=BG_PANEL))
        return b

    def _panel(self, parent, title, glyph="▮"):
        outer = tk.Frame(parent, bg=DIMMER, padx=1, pady=1)
        frame = tk.Frame(outer, bg=BG_PANEL)
        frame.pack(fill="both", expand=True)
        header = tk.Frame(frame, bg=BG_PANEL)
        header.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(header, text=glyph, font=FONT_MONO_B, bg=BG_PANEL,
                 fg=MAGENTA).pack(side="left")
        tk.Label(header, text=f" {title} ", font=FONT_MONO_B, bg=BG_PANEL,
                 fg=AMBER).pack(side="left")
        tk.Frame(header, bg=DIMMER, height=1).pack(side="left", fill="x",
                                                   expand=True, padx=(6, 0))
        return outer, frame

    def _entry(self, parent, textvariable=None, **kw):
        e = tk.Entry(parent, textvariable=textvariable, font=FONT_MONO,
                     bg=BG_FIELD, fg=CREAM, insertbackground=AMBER,
                     relief="flat", bd=0, highlightthickness=1,
                     highlightbackground=DIMMER, highlightcolor=EMBER,
                     selectbackground=DIMMER, selectforeground=CREAM, **kw)
        return e

    # --------------------------------------------------------------------- ui
    def _build_ui(self):
        # ── header ──────────────────────────────────────────────────────
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(head, text="▚▚", font=FONT_TITLE, bg=BG, fg=MAGENTA
                 ).pack(side="left")
        tk.Label(head, text=" YT-DLP DECK", font=FONT_TITLE, bg=BG, fg=AMBER
                 ).pack(side="left")
        tk.Label(head, text="  ~ warm synth hacker terminal ~", font=FONT_MONO_S,
                 bg=BG, fg=DIM).pack(side="left", pady=(6, 0))
        self.update_btn = self._neon_button(head, "⟳ UPDATE YT-DLP",
                                            self._update_ytdlp, color=EMBER)
        self.update_btn.pack(side="right")
        self.ytdlp_status = tk.Label(head, text="◌ checking yt-dlp...",
                                     font=FONT_MONO_S, bg=BG, fg=DIM)
        self.ytdlp_status.pack(side="right", padx=(0, 12), pady=(6, 0))

        # ── working directory bar ───────────────────────────────────────
        wd_outer, wd = self._panel(self, "WORKING DIRECTORY", "◈")
        wd_outer.pack(fill="x", padx=14, pady=6)
        row = tk.Frame(wd, bg=BG_PANEL)
        row.pack(fill="x", padx=10, pady=(4, 10))
        self.wd_entry = self._entry(row, textvariable=self.workdir)
        self.wd_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.wd_entry.bind("<Return>", lambda e: self._refresh_files())
        self._neon_button(row, "▲ UP", self._go_up).pack(side="left", padx=(8, 0))
        self._neon_button(row, "BROWSE", self._pick_dir).pack(side="left", padx=(6, 0))
        self._neon_button(row, "OPEN", self._open_dir, color=EMBER).pack(side="left", padx=(6, 0))
        self._neon_button(row, "REFRESH", self._refresh_files, color=EMBER).pack(side="left", padx=(6, 0))

        # ── status bar (packed first so the paned area can't squeeze it) ─
        status = tk.Frame(self, bg=BG_PANEL)
        status.pack(fill="x", side="bottom")
        self.status_lbl = tk.Label(status, text="◈ idle — feed me links",
                                   font=FONT_MONO_S, bg=BG_PANEL, fg=DIM,
                                   anchor="w")
        self.status_lbl.pack(side="left", padx=14, pady=4)
        self.progress_lbl = tk.Label(status, text="", font=FONT_MONO_S,
                                     bg=BG_PANEL, fg=AMBER, anchor="e")
        self.progress_lbl.pack(side="right", padx=14, pady=4)

        # ── resizable main area: vertical paned (main | log),
        #    inside it a horizontal paned (files | controls). Drag the
        #    ember-colored sashes to resize any section. ────────────────
        self.vpaned = tk.PanedWindow(self, orient="vertical", bg="#3a2517",
                                     sashwidth=6, sashpad=0, bd=0,
                                     relief="flat", opaqueresize=True)
        self.vpaned.pack(fill="both", expand=True, padx=14, pady=2)
        self.hpaned = tk.PanedWindow(self.vpaned, orient="horizontal",
                                     bg="#3a2517", sashwidth=6, sashpad=0,
                                     bd=0, relief="flat", opaqueresize=True)

        # left — file browser
        files_outer, files = self._panel(self.hpaned, "DIRECTORY CONTENTS", "◈")
        self.hpaned.add(files_outer, minsize=230, stretch="always")
        tree_wrap = tk.Frame(files, bg=BG_PANEL)
        tree_wrap.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.file_tree = ttk.Treeview(tree_wrap, style="Deck.Treeview",
                                      columns=("size", "modified"),
                                      show="tree headings", selectmode="browse")
        self.file_tree.heading("#0", text="name", anchor="w")
        self.file_tree.heading("size", text="size", anchor="e")
        self.file_tree.heading("modified", text="modified", anchor="w")
        self.file_tree.column("#0", width=260, stretch=True)
        self.file_tree.column("size", width=86, anchor="e", stretch=False)
        self.file_tree.column("modified", width=132, anchor="w", stretch=False)
        fsb = ttk.Scrollbar(tree_wrap, orient="vertical",
                            style="Deck.Vertical.TScrollbar",
                            command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=fsb.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        fsb.pack(side="right", fill="y")
        self.file_tree.bind("<Double-1>", self._on_file_double_click)
        # commands rows
        cmd = tk.Frame(files, bg=BG_PANEL)
        cmd.pack(fill="x", padx=10, pady=(2, 2))
        tk.Label(cmd, text="≫ COMMANDS", font=FONT_MONO_S, bg=BG_PANEL,
                 fg=MAGENTA).pack(side="left")
        self.dupe_btn = self._neon_button(cmd, "⧉ MARK DUPES", self._toggle_dupes)
        self.dupe_btn.pack(side="left", padx=(10, 0))
        self._neon_button(cmd, "✂ DELETE DUPES", self._delete_dupes,
                          color=RED).pack(side="left", padx=(6, 0))
        self._neon_button(cmd, "✕ NOT DUPES", self._ignore_selected,
                          color=EMBER).pack(side="left", padx=(6, 0))
        cmd2 = tk.Frame(files, bg=BG_PANEL)
        cmd2.pack(fill="x", padx=10, pady=(0, 4))
        self._neon_button(cmd2, "# RELABEL", self._relabel,
                          color=GREEN).pack(side="left", padx=(76, 0))
        self._neon_button(cmd2, "⚙", self._relabel_settings).pack(side="left",
                                                                  padx=(3, 0))
        self._neon_button(cmd2, "⌫ CACHE", self._clear_cache,
                          color=DIM).pack(side="right")
        foot = tk.Frame(files, bg=BG_PANEL)
        foot.pack(fill="x", padx=12, pady=(0, 8))
        self.file_count_lbl = tk.Label(foot, text="", font=FONT_MONO_S,
                                       bg=BG_PANEL, fg=DIM, anchor="w")
        self.file_count_lbl.pack(side="left", fill="x", expand=True)
        for i, c in enumerate(DUPE_COLORS):
            self.file_tree.tag_configure(f"dupe{i}", foreground=c)

        # right — link input + options + queue
        right = tk.Frame(self.hpaned, bg=BG)
        self.hpaned.add(right, minsize=340, stretch="always")
        self.vpaned.add(self.hpaned, minsize=280, stretch="always")
        right.rowconfigure(2, weight=1)
        right.columnconfigure(0, weight=1)

        # link input
        link_outer, link = self._panel(right, "LINK INPUT", "◉")
        link_outer.grid(row=0, column=0, sticky="ew")
        lrow = tk.Frame(link, bg=BG_PANEL)
        lrow.pack(fill="x", padx=10, pady=(4, 6))
        self.url_entry = self._entry(lrow)
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.url_entry.bind("<Return>", lambda e: self._add_to_queue())
        brow = tk.Frame(link, bg=BG_PANEL)
        brow.pack(fill="x", padx=10, pady=(0, 10))
        self._neon_button(brow, "+ QUEUE", self._add_to_queue).pack(side="left")
        self._neon_button(brow, "+ QUEUE FROM CLIPBOARD", self._add_from_clipboard
                          ).pack(side="left", padx=(6, 0))
        self._neon_button(brow, "▶ SOLO RUN", self._solo_run, color=GREEN
                          ).pack(side="right")

        # options
        opt_outer, opt = self._panel(right, "OPTIONS", "◎")
        opt_outer.grid(row=1, column=0, sticky="ew", pady=6)
        orow = tk.Frame(opt, bg=BG_PANEL)
        orow.pack(fill="x", padx=10, pady=(4, 6))
        tk.Label(orow, text="format:", font=FONT_MONO_S, bg=BG_PANEL,
                 fg=DIM).pack(side="left")
        combo = ttk.Combobox(orow, style="Deck.TCombobox", font=FONT_MONO_S,
                             textvariable=self.format_choice,
                             values=list(FORMAT_PRESETS), state="readonly",
                             width=34)
        combo.pack(side="left", padx=(6, 0), fill="x", expand=True)
        crow = tk.Frame(opt, bg=BG_PANEL)
        crow.pack(fill="x", padx=10, pady=(0, 10))
        for text, var in (("allow playlists", self.playlist_mode),
                          ("embed thumbnail", self.embed_thumb)):
            tk.Checkbutton(crow, text=text, variable=var, font=FONT_MONO_S,
                           bg=BG_PANEL, fg=CREAM, activebackground=BG_PANEL,
                           activeforeground=AMBER, selectcolor=BG_FIELD,
                           highlightthickness=0, bd=0
                           ).pack(side="left", padx=(0, 14))
        tk.Label(crow, text="parallel jobs:", font=FONT_MONO_S, bg=BG_PANEL,
                 fg=DIM).pack(side="left", padx=(4, 0))
        pj = ttk.Combobox(crow, style="Deck.TCombobox", font=FONT_MONO_S,
                          textvariable=self.parallel_jobs,
                          values=["1", "2", "3", "4"], state="readonly",
                          width=3)
        pj.pack(side="left", padx=(6, 0))

        # queue
        q_outer, q = self._panel(right, "DOWNLOAD QUEUE", "≣")
        q_outer.grid(row=2, column=0, sticky="nsew")
        q_wrap = tk.Frame(q, bg=BG_PANEL)
        q_wrap.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.queue_tree = ttk.Treeview(q_wrap, style="Deck.Treeview",
                                       columns=("progress", "speed", "eta", "status"),
                                       show="tree headings",
                                       selectmode="extended")
        self.queue_tree.heading("#0", text="url", anchor="w")
        self.queue_tree.heading("progress", text="prog", anchor="e")
        self.queue_tree.heading("speed", text="rate", anchor="e")
        self.queue_tree.heading("eta", text="eta", anchor="e")
        self.queue_tree.heading("status", text="status", anchor="w")
        self.queue_tree.column("#0", width=230, stretch=True)
        self.queue_tree.column("progress", width=58, anchor="e", stretch=False)
        self.queue_tree.column("speed", width=86, anchor="e", stretch=False)
        self.queue_tree.column("eta", width=56, anchor="e", stretch=False)
        self.queue_tree.column("status", width=90, anchor="w", stretch=False)
        qsb = ttk.Scrollbar(q_wrap, orient="vertical",
                            style="Deck.Vertical.TScrollbar",
                            command=self.queue_tree.yview)
        self.queue_tree.configure(yscrollcommand=qsb.set)
        self.queue_tree.pack(side="left", fill="both", expand=True)
        qsb.pack(side="right", fill="y")
        self.queue_tree.tag_configure("queued", foreground=CREAM)
        self.queue_tree.tag_configure("running", foreground=AMBER)
        self.queue_tree.tag_configure("done", foreground=GREEN)
        self.queue_tree.tag_configure("error", foreground=RED)
        qbtns = tk.Frame(q, bg=BG_PANEL)
        qbtns.pack(fill="x", padx=10, pady=(0, 10))
        self.batch_btn = self._neon_button(qbtns, "▶▶ RUN BATCH", self._run_batch,
                                           color=GREEN, big=True)
        self.batch_btn.pack(side="left")
        self.stop_btn = self._neon_button(qbtns, "■ STOP", self._stop, color=RED)
        self.stop_btn.pack(side="left", padx=(8, 0))
        self._neon_button(qbtns, "REMOVE SEL", self._remove_selected,
                          color=EMBER).pack(side="right", padx=(6, 0))
        self._neon_button(qbtns, "CLEAR DONE", self._clear_done,
                          color=EMBER).pack(side="right")

        # ── log console (bottom pane of the vertical split) ─────────────
        log_outer, logp = self._panel(self.vpaned, "TRANSMISSION LOG", "▸")
        self.vpaned.add(log_outer, minsize=80, stretch="never")
        log_wrap = tk.Frame(logp, bg=BG_PANEL)
        log_wrap.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log = tk.Text(log_wrap, height=9, font=FONT_MONO_S, bg=BG,
                           fg=CREAM, insertbackground=AMBER, relief="flat",
                           bd=0, wrap="word", state="disabled",
                           highlightthickness=1, highlightbackground=DIMMER)
        lsb = ttk.Scrollbar(log_wrap, orient="vertical",
                            style="Deck.Vertical.TScrollbar",
                            command=self.log.yview)
        self.log.configure(yscrollcommand=lsb.set)
        self.log.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")
        for tag, color in (("sys", DIM), ("ok", GREEN), ("err", RED),
                           ("hot", AMBER), ("mag", MAGENTA)):
            self.log.tag_configure(tag, foreground=color)

        self._log_line("▚▚ YT-DLP DECK online. warm synth hacker mode engaged.", "mag")

    # ------------------------------------------------------------------- log
    def _log_line(self, text, tag="sys"):
        self.log.configure(state="normal")
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert("end", f"[{stamp}] ", "sys")
        self.log.insert("end", text + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------ yt-dlp env
    def _ytdlp_cmd(self):
        exe = shutil.which("yt-dlp")
        if exe:
            return [exe]
        # fallback: python -m yt_dlp
        try:
            r = subprocess.run([sys.executable, "-m", "yt_dlp", "--version"],
                               capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0)
            if r.returncode == 0:
                return [sys.executable, "-m", "yt_dlp"]
        except Exception:
            pass
        return None

    def _check_ytdlp(self):
        def work():
            cmd = self._ytdlp_cmd()
            if cmd:
                try:
                    r = subprocess.run(cmd + ["--version"], capture_output=True,
                                       text=True,
                                       creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0)
                    ver = r.stdout.strip()
                    self.ui_queue.put(("ytdlp_ok", ver))
                except Exception:
                    self.ui_queue.put(("ytdlp_missing", None))
            else:
                self.ui_queue.put(("ytdlp_missing", None))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------- directory
    def _go_up(self):
        d = os.path.normpath(self.workdir.get())
        parent = os.path.dirname(d)
        if parent and parent != d:
            self.workdir.set(parent)
            self._refresh_files()

    def _pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.workdir.get() or os.path.expanduser("~"))
        if d:
            self.workdir.set(os.path.normpath(d))
            self._refresh_files()

    def _open_dir(self):
        d = self.workdir.get()
        if not os.path.isdir(d):
            self._log_line(f"✗ not a directory: {d}", "err")
            return
        if IS_WINDOWS:
            os.startfile(d)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def _refresh_files(self):
        for iid in self.file_tree.get_children():
            self.file_tree.delete(iid)
        d = self.workdir.get()
        if not os.path.isdir(d):
            self.file_count_lbl.config(text="✗ directory does not exist", fg=RED)
            return
        try:
            entries = sorted(os.scandir(d), key=lambda e: (e.is_file(), e.name.lower()))
        except OSError as exc:
            self.file_count_lbl.config(text=f"✗ {exc}", fg=RED)
            return
        n_files = n_dirs = 0
        total = 0
        file_rows = []   # (name, path, size, iid)
        for e in entries:
            try:
                st = e.stat()
                mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
                if e.is_dir():
                    n_dirs += 1
                    self.file_tree.insert("", "end", text=f"▸ {e.name}/",
                                          values=("—", mtime))
                else:
                    n_files += 1
                    total += st.st_size
                    iid = self.file_tree.insert("", "end", text=f"  {e.name}",
                                                values=(human_size(st.st_size), mtime))
                    file_rows.append((e.name, e.path, st.st_size, iid))
            except OSError:
                continue
        summary = f"◈ {n_dirs}d · {n_files}f · {human_size(total)}"
        self.file_count_lbl.config(text=summary, fg=DIM)
        self.scan_token += 1
        if self.mark_dupes.get() and file_rows:
            self.file_count_lbl.config(text=summary + " · ⧉ scanning…",
                                       fg=AMBER)
            self._file_iids = {n: iid for n, _, _, iid in file_rows}
            threading.Thread(
                target=self._scan_dupes,
                args=(self.scan_token, [(n, p, s) for n, p, s, _ in file_rows],
                      summary),
                daemon=True).start()

    # ------------------------------------------------------- cache persistence
    def _load_cache(self):
        self.ignored_pairs = set()   # {(dir, nameA, nameB)} — survives restarts
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {}
            self.ignored_pairs = {tuple(x) for x in data.pop("_ignored", [])
                                  if isinstance(x, list) and len(x) == 3}
            return data
        except Exception:
            return {}

    def _save_cache(self):
        try:
            with self.cache_lock:
                cache = self.media_cache
                if len(cache) > CACHE_MAX_ENTRIES:
                    # drop oldest-inserted entries (dict preserves insert order)
                    cache = dict(list(cache.items())[-CACHE_MAX_ENTRIES:])
                    self.media_cache = cache
                tmp = CACHE_FILE + ".tmp"
                out = dict(cache)
                out["_ignored"] = [list(t) for t in self.ignored_pairs]
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(out, f)
                os.replace(tmp, CACHE_FILE)
        except Exception:
            pass  # cache is an optimization — never let it break a scan

    def _clear_cache(self):
        n = len(self.media_cache)
        if n and not self._confirm(
                "CLEAR CACHE",
                f"Forget {n} cached scan entries and delete the cache file?\n"
                "The next dupe scan will re-probe everything from scratch."):
            self._log_line("⌫ cache clear cancelled", "sys")
            return
        self.media_cache = {}
        try:
            os.remove(CACHE_FILE)
        except OSError:
            pass
        self._log_line(f"⌫ scan cache cleared ({n} entries)", "ok")
        if self.mark_dupes.get():
            self._refresh_files()

    def _prune_cache(self, dirpath, live_keys):
        """Drop cache entries for this folder that no longer match a real
        file (deleted, renamed, or re-downloaded). Other folders' entries
        are left alone."""
        d = os.path.normpath(dirpath)
        stale = [k for k in self.media_cache
                 if os.path.dirname(k.rsplit("|", 2)[0]) == d
                 and k not in live_keys]
        for k in stale:
            del self.media_cache[k]
        return len(stale)

    def _scan_dupes(self, token, files, summary):
        """Background: probe durations + frame hashes, then find groups.
        Built for big folders (1500+ files): work fans out over a thread
        pool of ffprobe/ffmpeg subprocesses, results persist in an on-disk
        cache keyed by path+size+mtime, so only NEW files cost anything
        on later scans. Progress streams to the footer as it goes."""
        media = None

        def prog(msg):
            self.ui_queue.put(("scan_prog", (token, summary, msg)))

        def cancelled():
            return token != self.scan_token

        if shutil.which("ffprobe") and shutil.which("ffmpeg"):
            media = {}
            paths = {n: p for n, p, _ in files}
            keys = {}
            probe_jobs = []
            for name, path, size in files:
                if os.path.splitext(name)[1].lower() not in MEDIA_EXTS:
                    continue
                try:
                    keys[name] = cache_key(path, size, os.path.getmtime(path))
                except OSError:
                    continue
                if keys[name] in self.media_cache:
                    cached = self.media_cache[keys[name]]
                    if cached:
                        media[name] = dict(cached)
                else:
                    probe_jobs.append(name)
            if files:
                pruned = self._prune_cache(os.path.dirname(files[0][1]),
                                           set(keys.values()))
                if pruned:
                    self.ui_queue.put(("log", (f"⌫ pruned {pruned} stale cache "
                                               "entr(y/ies) for this folder", "sys")))
            # pass 1: durations — parallel ffprobe fan-out
            if probe_jobs:
                done = 0
                with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as ex:
                    futs = {ex.submit(probe_media, paths[n]): n for n in probe_jobs}
                    for fut in as_completed(futs):
                        if cancelled():
                            ex.shutdown(wait=False, cancel_futures=True)
                            return
                        n = futs[fut]
                        info = fut.result()
                        self.media_cache[keys[n]] = dict(info) if info else None
                        if info:
                            media[n] = dict(info)
                        done += 1
                        if done % 20 == 0 or done == len(probe_jobs):
                            prog(f"⧉ probing {done}/{len(probe_jobs)}")
                        if done % 100 == 0:
                            self._save_cache()  # checkpoint: crash loses ≤100
            # pass 2: frame hashes, only for files inside a duration cluster
            # (videos with no runtime-neighbor can't have a content dupe)
            vids = sorted(((n, m) for n, m in media.items() if m["video"]),
                          key=lambda x: x[1]["dur"])
            need = set()
            for i in range(len(vids)):
                for j in range(i + 1, len(vids)):
                    if vids[j][1]["dur"] - vids[i][1]["dur"] > max(1.5, 0.01 * vids[i][1]["dur"]):
                        break
                    need.add(vids[i][0])
                    need.add(vids[j][0])
            hash_jobs = [n for n in need
                         if "ph3" not in (self.media_cache.get(keys[n]) or {})]
            if hash_jobs:
                done = 0
                with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as ex:
                    futs = {ex.submit(frame_hashes, paths[n], media[n]["dur"]): n
                            for n in hash_jobs}
                    for fut in as_completed(futs):
                        if cancelled():
                            ex.shutdown(wait=False, cancel_futures=True)
                            self._save_cache()  # keep what we paid for
                            return
                        n = futs[fut]
                        cached = self.media_cache.get(keys[n])
                        if cached is not None:
                            cached["ph3"] = fut.result()
                        done += 1
                        if done % 10 == 0 or done == len(hash_jobs):
                            prog(f"⧉ comparing frames {done}/{len(hash_jobs)}")
                        if done % 50 == 0:
                            self._save_cache()  # checkpoint: crash loses ≤50
            for n in need:
                cached = self.media_cache.get(keys.get(n)) or {}
                if cached.get("ph3"):
                    media[n]["phash"] = cached["ph3"]
            self._save_cache()
        else:
            self.ui_queue.put(("log", ("△ ffmpeg/ffprobe not found — content-based "
                                       "dupe detection off, using names only", "hot")))
        prog("⧉ grouping…")
        d = os.path.normpath(os.path.dirname(files[0][1])) if files else ""
        ignored = {frozenset((a, b)) for dd, a, b in self.ignored_pairs
                   if dd == d}
        groups = find_dupe_groups(files, media, ignored)
        if not cancelled():
            self.ui_queue.put(("dupes", (token, groups, summary)))

    # -------------------------------------------------------------- commands
    def _confirm(self, title, msg):
        return messagebox.askyesno(title, msg, parent=self)

    def _toggle_dupes(self):
        self.mark_dupes.set(not self.mark_dupes.get())
        self.dupe_btn.config(text="⧉ UNMARK DUPES" if self.mark_dupes.get()
                             else "⧉ MARK DUPES")
        if not self.mark_dupes.get():
            self.last_dupes = None
        self._refresh_files()

    def _delete_dupes(self):
        if not self.mark_dupes.get() or self.last_dupes is None:
            self._log_line("✗ run ⧉ MARK DUPES first and let the scan finish", "err")
            return
        d = self.workdir.get()
        pairs = {}
        for name, (gi, conf) in self.last_dupes.items():
            pairs.setdefault(gi, {"names": [], "conf": conf})["names"].append(name)
        victims, skipped = [], 0
        for g in pairs.values():
            if len(g["names"]) != 2:
                continue
            if not g["conf"]:
                skipped += 1
                continue
            a, b = g["names"]
            try:
                sa = os.path.getsize(os.path.join(d, a))
                sb = os.path.getsize(os.path.join(d, b))
            except OSError:
                continue
            # delete the smaller; on a tie keep the alphabetically first
            if (sa, b.lower()) < (sb, a.lower()):
                victims.append((a, b))   # (deleted, kept)
            else:
                victims.append((b, a))
        if skipped:
            self._log_line(f"≈ skipped {skipped} tentative pair(s) — audio "
                           "duration matches are guesses, handle those by hand", "hot")
        if not victims:
            self._log_line("✗ no confident ⧉ pairs to delete", "err")
            return
        total = 0
        for v, _ in victims:
            try:
                total += os.path.getsize(os.path.join(d, v))
            except OSError:
                pass
        listing = "\n".join(f"  ✂ {v}" for v, _ in victims[:8])
        if len(victims) > 8:
            listing += f"\n  … and {len(victims) - 8} more"
        where = "the Recycle Bin" if IS_WINDOWS else "_DECK_TRASH"
        if not self._confirm("DELETE DUPES",
                             f"Send {len(victims)} file(s) ({human_size(total)}) "
                             f"to {where}?\n"
                             f"The smaller file of each ⧉ pair goes:\n\n{listing}"):
            self._log_line("✂ delete cancelled", "sys")
            return
        removed = 0
        log_lines = []
        for v, kept in victims:
            try:
                send_to_trash(os.path.join(d, v))
                removed += 1
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                log_lines.append(f"{stamp}  DELETED: {v}  (kept: {kept})")
                self._log_line(f"✂ trashed {v}", "ok")
            except OSError as exc:
                self._log_line(f"✗ couldn't delete {v}: {exc}", "err")
        if log_lines:
            try:
                with open(os.path.join(d, "deck_deleted.log"), "a",
                          encoding="utf-8") as f:
                    f.write("\n".join(log_lines) + "\n")
            except OSError:
                pass
        self._log_line(f"✂ {removed} dupe(s) → {where} — rescanning", "mag")
        self._refresh_files()   # leftover triples get re-paired here

    def _ignore_selected(self):
        """✕ NOT DUPES — select one file of a marked pair first. The pair is
        remembered (survives restarts) and will never be linked again."""
        if not self.last_dupes:
            self._log_line("✗ no dupe marks — run ⧉ MARK DUPES first", "err")
            return
        names = [re.sub(r"^[⧉≈]\d+\s+", "",
                        self.file_tree.item(i, "text").strip())
                 for i in self.file_tree.selection()]
        gis = {self.last_dupes[n][0] for n in names if n in self.last_dupes}
        if not gis:
            self._log_line("✗ select a ⧉/≈ marked file first, then ✕ NOT DUPES", "err")
            return
        by_group = {}
        for n, (gi, _) in self.last_dupes.items():
            by_group.setdefault(gi, []).append(n)
        d = os.path.normpath(self.workdir.get())
        added = 0
        for gi in gis:
            pair = sorted(by_group[gi])
            if len(pair) == 2:
                self.ignored_pairs.add((d, pair[0], pair[1]))
                added += 1
        self._save_cache()
        self._log_line(f"✕ {added} pair(s) marked NOT dupes — they won't be "
                       "matched again", "ok")
        self._refresh_files()

    # -------------------------------------------------------------- relabel
    def _relabel_settings(self):
        win = tk.Toplevel(self)
        win.title("RELABEL SETTINGS")
        win.configure(bg=BG, padx=16, pady=14)
        win.transient(self)
        win.grab_set()
        win.geometry(f"+{self.winfo_rootx() + 220}+{self.winfo_rooty() + 160}")
        tk.Label(win, text="⚙ RELABEL SETTINGS", font=FONT_MONO_B, bg=BG,
                 fg=AMBER).grid(row=0, column=0, columnspan=2, sticky="w",
                                pady=(0, 10))
        tk.Label(win, text="template — put [increment] where the number goes:",
                 font=FONT_MONO_S, bg=BG, fg=DIM).grid(row=1, column=0,
                                                       columnspan=2, sticky="w")
        self._entry(win, textvariable=self.relabel_template, width=44
                    ).grid(row=2, column=0, columnspan=2, sticky="ew",
                           ipady=4, pady=(2, 10))
        tk.Label(win, text="start at:", font=FONT_MONO_S, bg=BG,
                 fg=DIM).grid(row=3, column=0, sticky="w")
        self._entry(win, textvariable=self.relabel_start, width=6
                    ).grid(row=3, column=1, sticky="w", ipady=3)
        tk.Label(win, text="zero-pad width (0 = off):", font=FONT_MONO_S, bg=BG,
                 fg=DIM).grid(row=4, column=0, sticky="w", pady=(6, 0))
        self._entry(win, textvariable=self.relabel_pad, width=6
                    ).grid(row=4, column=1, sticky="w", ipady=3, pady=(6, 0))
        tk.Label(win, text="number files by:", font=FONT_MONO_S, bg=BG,
                 fg=DIM).grid(row=5, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(win, style="Deck.TCombobox", font=FONT_MONO_S,
                     textvariable=self.relabel_order,
                     values=["name", "modified"], state="readonly", width=10
                     ).grid(row=5, column=1, sticky="w", pady=(6, 0))
        preview = tk.Label(win, text="", font=FONT_MONO_S, bg=BG, fg=EMBER)
        preview.grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))

        def upd(*_):
            try:
                n = int(self.relabel_start.get() or 1)
                pad = int(self.relabel_pad.get() or 0)
                ex = self.relabel_template.get().replace(
                    "[increment]", str(n).zfill(pad))
                preview.config(text=f"example: {ex}.mp4")
            except ValueError:
                preview.config(text="example: (start/pad must be numbers)")
        for var in (self.relabel_template, self.relabel_start, self.relabel_pad):
            var.trace_add("write", upd)
        upd()
        self._neon_button(win, "DONE", win.destroy, color=GREEN, big=True
                          ).grid(row=7, column=0, columnspan=2, pady=(14, 0))

    def _relabel(self):
        d = self.workdir.get()
        if not os.path.isdir(d):
            self._log_line("✗ working directory does not exist", "err")
            return
        tmpl = self.relabel_template.get().strip()
        if "[increment]" not in tmpl:
            self._log_line("✗ template needs an [increment] token — opening ⚙ settings", "err")
            self._relabel_settings()
            return
        try:
            n = int(self.relabel_start.get() or 1)
            pad = int(self.relabel_pad.get() or 0)
        except ValueError:
            self._log_line("✗ start / pad must be numbers — check ⚙ settings", "err")
            return
        try:
            entries = [e for e in os.scandir(d) if e.is_file()]
        except OSError as exc:
            self._log_line(f"✗ {exc}", "err")
            return
        if self.relabel_order.get() == "modified":
            entries.sort(key=lambda e: e.stat().st_mtime)
        else:
            entries.sort(key=lambda e: e.name.lower())
        plan = []
        for e in entries:
            ext = os.path.splitext(e.name)[1]
            base = tmpl.replace("[increment]", str(n).zfill(pad))
            base = re.sub(r'[<>:"/\\|?*]', "_", base).rstrip(" .")
            new = base + ext
            if new != e.name:
                plan.append((e.name, new))
            n += 1
        if not plan:
            self._log_line("# nothing to rename", "sys")
            return
        preview = "\n".join(f"  {o}\n    → {w}" for o, w in plan[:4])
        if len(plan) > 4:
            preview += f"\n  … and {len(plan) - 4} more"
        if not self._confirm("RELABEL",
                             f"Rename {len(plan)} file(s) in this folder?\n\n{preview}"):
            self._log_line("# relabel cancelled", "sys")
            return
        # two-phase rename so old and new names can never collide mid-way
        staged = []
        try:
            for i, (old, new) in enumerate(plan):
                tmp = f"__decktmp_{i}__"
                os.rename(os.path.join(d, old), os.path.join(d, tmp))
                staged.append((tmp, new))
            for tmp, new in staged:
                os.rename(os.path.join(d, tmp), os.path.join(d, new))
        except OSError as exc:
            self._log_line(f"✗ relabel error: {exc} — check folder for "
                           "__decktmp_ files", "err")
            self._refresh_files()
            return
        self._log_line(f"# relabeled {len(plan)} file(s)", "ok")
        self._refresh_files()

    def _on_file_double_click(self, _):
        sel = self.file_tree.selection()
        if not sel:
            return
        name = self.file_tree.item(sel[0], "text").strip()
        name = re.sub(r"^[⧉≈]\d+\s+", "", name)
        if name.startswith("▸ "):
            sub = os.path.join(self.workdir.get(), name[2:].rstrip("/"))
            self.workdir.set(os.path.normpath(sub))
            self._refresh_files()
        else:
            path = os.path.join(self.workdir.get(), name)
            if os.path.isfile(path):
                if IS_WINDOWS:
                    os.startfile(path)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", path])
                else:
                    subprocess.Popen(["xdg-open", path])

    # ------------------------------------------------------------------ queue
    def _extract_urls(self, text):
        return re.findall(r"https?://\S+", text)

    def _add_urls(self, urls):
        added = 0
        existing = {j["url"] for j in self.job_queue if j["status"] in ("queued", "running")}
        for u in urls:
            u = u.strip().rstrip(",;")
            if not u:
                continue
            cu = canonical_url(u, self.playlist_mode.get())
            if cu != u and "playlist?list=" in cu:
                self._log_line(f"⇢ queued as full playlist: {cu}", "hot")
            u = cu
            if u in existing:
                continue
            iid = self.queue_tree.insert("", "end", text=u,
                                         values=("", "", "", "◌ queued"),
                                         tags=("queued",))
            self.job_queue.append({"url": u, "status": "queued", "iid": iid})
            existing.add(u)
            added += 1
        if added:
            self._log_line(f"+ {added} link(s) queued", "hot")
        return added

    def _add_to_queue(self):
        urls = self._extract_urls(self.url_entry.get())
        if not urls:
            self._log_line("✗ no url found in input", "err")
            return
        self._add_urls(urls)
        self.url_entry.delete(0, "end")

    def _add_from_clipboard(self):
        try:
            urls = self._extract_urls(self.clipboard_get())
        except tk.TclError:
            urls = []
        if not urls:
            self._log_line("✗ no urls on clipboard", "err")
            return
        self._add_urls(urls)

    def _remove_selected(self):
        for iid in self.queue_tree.selection():
            job = next((j for j in self.job_queue if j["iid"] == iid), None)
            if job and job["status"] == "running":
                continue  # can't remove a running job
            if job:
                self.job_queue.remove(job)
            self.queue_tree.delete(iid)

    def _clear_done(self):
        for job in [j for j in self.job_queue if j["status"] in ("done", "error")]:
            self.queue_tree.delete(job["iid"])
            self.job_queue.remove(job)

    # -------------------------------------------------------------- download
    def _build_cmd(self, url):
        cmd = list(self._ytdlp_cmd() or ["yt-dlp"])
        cmd += FORMAT_PRESETS[self.format_choice.get()]
        cmd += ["--newline", "--no-colors",
                "-N", "4",  # concurrent fragment downloads — big speed win
                "--no-overwrites",  # never re-download to an existing filename
                "-o", "%(title)s [%(id)s].%(ext)s",
                "-P", self.workdir.get()]
        if not self.playlist_mode.get():
            cmd.append("--no-playlist")
        if self.embed_thumb.get():
            cmd.append("--embed-thumbnail")
        cmd.append(url)
        return cmd

    def _solo_run(self):
        urls = self._extract_urls(self.url_entry.get())
        if not urls:
            self._log_line("✗ paste a link first, then hit SOLO RUN", "err")
            return
        self._add_urls(urls)
        self.url_entry.delete(0, "end")
        self._run_batch()

    def _run_batch(self):
        if self.worker and self.worker.is_alive():
            self._log_line("… already running — links will be picked up by the current batch", "sys")
            return
        if not os.path.isdir(self.workdir.get()):
            self._log_line("✗ working directory does not exist", "err")
            return
        if not any(j["status"] == "queued" for j in self.job_queue):
            self._log_line("✗ queue is empty", "err")
            return
        self.stop_requested = False
        self.worker = threading.Thread(target=self._pool_manager, daemon=True)
        self.worker.start()

    def _pool_manager(self):
        try:
            n = max(1, min(4, int(self.parallel_jobs.get())))
        except ValueError:
            n = 1
        tally = {"done": 0, "err": 0}
        threads = [threading.Thread(target=self._job_worker, args=(tally,),
                                    daemon=True) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if self.stop_requested:
            self.ui_queue.put(("log", ("■ stopped by operator", "err")))
            self.ui_queue.put(("status", "◈ stopped — queue preserved"))
        else:
            self.ui_queue.put(("log", (f"▚▚ batch complete — {tally['done']} ok · {tally['err']} failed", "mag")))
            self.ui_queue.put(("status", f"◈ idle — last batch: {tally['done']} ok · {tally['err']} failed"))
        self.ui_queue.put(("progress", ""))
        self.ui_queue.put(("refresh_files", None))

    def _job_worker(self, tally):
        while not self.stop_requested:
            with self.jobs_lock:
                job = next((j for j in self.job_queue if j["status"] == "queued"), None)
                if job is None:
                    return
                job["status"] = "running"
                active = sum(1 for j in self.job_queue if j["status"] == "running")
            self.ui_queue.put(("job_status", (job["iid"], "running", "▸ running")))
            self.ui_queue.put(("status", f"▸ {active} active — {job['url'][:60]}"))
            self.ui_queue.put(("log", (f"▸ START {job['url']}", "hot")))
            try:
                cmd = self._build_cmd(job["url"])
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1,
                    creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0)
                with self.procs_lock:
                    self.procs[job["iid"]] = proc
                for line in proc.stdout:
                    line = line.rstrip()
                    if not line:
                        continue
                    dl = DL_RE.match(line)
                    if dl:
                        pct, _size, rate, eta = dl.groups()
                        self.ui_queue.put(("job_progress",
                                           (job["iid"], f"{pct}%",
                                            f"{rate}/s" if rate else "",
                                            eta or "",
                                            rate_to_bytes(rate))))
                    else:
                        self.ui_queue.put(("log", (line, "sys")))
                proc.wait()
                with self.procs_lock:
                    self.procs.pop(job["iid"], None)
                if self.stop_requested:
                    job["status"] = "queued"
                    self.ui_queue.put(("job_status", (job["iid"], "queued", "◌ queued")))
                    return
                if proc.returncode == 0:
                    job["status"] = "done"
                    tally["done"] += 1
                    self.ui_queue.put(("job_status", (job["iid"], "done", "✓ done")))
                    self.ui_queue.put(("log", (f"✓ DONE {job['url']}", "ok")))
                else:
                    job["status"] = "error"
                    tally["err"] += 1
                    self.ui_queue.put(("job_status", (job["iid"], "error", f"✗ exit {proc.returncode}")))
                    self.ui_queue.put(("log", (f"✗ FAILED (exit {proc.returncode}) {job['url']}", "err")))
            except FileNotFoundError:
                job["status"] = "error"
                tally["err"] += 1
                self.ui_queue.put(("job_status", (job["iid"], "error", "✗ no yt-dlp")))
                self.ui_queue.put(("log", ("✗ yt-dlp not found — install with:  pip install yt-dlp", "err")))
                return
            except Exception as exc:
                job["status"] = "error"
                tally["err"] += 1
                with self.procs_lock:
                    self.procs.pop(job["iid"], None)
                self.ui_queue.put(("job_status", (job["iid"], "error", "✗ error")))
                self.ui_queue.put(("log", (f"✗ {exc}", "err")))
            self.ui_queue.put(("refresh_files", None))

    def _stop(self):
        if not (self.worker and self.worker.is_alive()):
            self._log_line("nothing running", "sys")
            return
        self.stop_requested = True
        with self.procs_lock:
            procs = list(self.procs.values())
        for proc in procs:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self._log_line("■ stop requested…", "err")

    # ---------------------------------------------------------- self-update
    def _update_ytdlp(self):
        if self.updating:
            return
        if self.worker and self.worker.is_alive():
            self._log_line("✗ can't update while downloads are running", "err")
            return
        self.updating = True
        self.update_btn.config(state="disabled")
        self._log_line("⟳ updating yt-dlp…", "hot")

        def work():
            flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
            ok = False
            cmd = self._ytdlp_cmd()
            # try native self-update first (works for the standalone exe)
            if cmd and len(cmd) == 1:
                try:
                    r = subprocess.run(cmd + ["-U"], capture_output=True,
                                       text=True, creationflags=flags, timeout=300)
                    out = (r.stdout + r.stderr).strip()
                    for line in out.splitlines():
                        self.ui_queue.put(("log", (line, "sys")))
                    ok = r.returncode == 0 and "pip" not in out.lower()
                except Exception as exc:
                    self.ui_queue.put(("log", (f"✗ self-update failed: {exc}", "err")))
            # fall back to pip (covers pip-installed yt-dlp, or fresh install)
            if not ok:
                try:
                    r = subprocess.run([sys.executable, "-m", "pip", "install",
                                        "--upgrade", "yt-dlp"],
                                       capture_output=True, text=True,
                                       creationflags=flags, timeout=600)
                    tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
                    for line in tail:
                        self.ui_queue.put(("log", (line, "sys")))
                    ok = r.returncode == 0
                except Exception as exc:
                    self.ui_queue.put(("log", (f"✗ pip update failed: {exc}", "err")))
            self.ui_queue.put(("log", ("✓ update finished — rechecking version"
                                       if ok else "✗ update failed — see log above",
                                       "ok" if ok else "err")))
            self.ui_queue.put(("update_done", None))

        threading.Thread(target=work, daemon=True).start()

    def _update_aggregate(self):
        active = sum(1 for j in self.job_queue if j["status"] == "running")
        total = sum(self.job_speeds.values())
        if active and total:
            self.progress_lbl.config(
                text=f"Σ {human_size(total)}/s across {active} job(s)")
        elif active:
            self.progress_lbl.config(text=f"{active} job(s) active")
        else:
            self.progress_lbl.config(text="")

    # ---------------------------------------------------------- ui pump
    def _drain_ui_queue(self):
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._log_line(*payload)
                elif kind == "status":
                    self.status_lbl.config(text=payload, fg=AMBER)
                elif kind == "progress":
                    self.progress_lbl.config(text=payload)
                elif kind == "job_status":
                    iid, tag, label = payload
                    if self.queue_tree.exists(iid):
                        if tag == "running":
                            self.queue_tree.item(iid, tags=(tag,))
                            self.queue_tree.set(iid, "status", label)
                        else:
                            # terminal/reset states clear the live columns
                            self.queue_tree.item(iid, values=("", "", "", label),
                                                 tags=(tag,))
                            self.job_speeds.pop(iid, None)
                            self._update_aggregate()
                elif kind == "job_progress":
                    iid, pct, rate, eta, bps = payload
                    if self.queue_tree.exists(iid):
                        self.queue_tree.set(iid, "progress", pct)
                        self.queue_tree.set(iid, "speed", rate)
                        self.queue_tree.set(iid, "eta", eta)
                    self.job_speeds[iid] = bps
                    self._update_aggregate()
                elif kind == "refresh_files":
                    self._refresh_files()
                elif kind == "scan_prog":
                    token, summary, msg = payload
                    if token == self.scan_token:
                        self.file_count_lbl.config(text=f"{summary} · {msg}",
                                                   fg=AMBER)
                elif kind == "dupes":
                    token, groups, summary = payload
                    if token != self.scan_token:
                        continue  # directory changed since this scan started
                    self.last_dupes = groups
                    for name, (g, conf) in groups.items():
                        iid = getattr(self, "_file_iids", {}).get(name)
                        if iid and self.file_tree.exists(iid):
                            mark = "⧉" if conf else "≈"
                            self.file_tree.item(
                                iid, text=f"{mark}{g + 1} {name}",
                                tags=(f"dupe{g % len(DUPE_COLORS)}",))
                    conf_g = {g for g, c in groups.values() if c}
                    tent_g = {g for g, c in groups.values() if not c}
                    parts = []
                    if conf_g:
                        parts.append(f"⧉ {len(conf_g)} pair(s)")
                    if tent_g:
                        parts.append(f"≈ {len(tent_g)} tentative")
                    self.file_count_lbl.config(
                        text=summary + " · " + (" · ".join(parts) if parts
                                                else "no dupes"),
                        fg=DIM)
                elif kind == "ytdlp_ok":
                    self.ytdlp_status.config(text=f"● yt-dlp {payload}", fg=GREEN)
                    self._log_line(f"● yt-dlp {payload} detected", "ok")
                    if not shutil.which("ffmpeg"):
                        self._log_line("△ ffmpeg not found — merging/mp3 extraction may fail. "
                                       "Install ffmpeg and put it on PATH.", "hot")
                elif kind == "update_done":
                    self.updating = False
                    self.update_btn.config(state="normal")
                    self._check_ytdlp()
                elif kind == "ytdlp_missing":
                    self.ytdlp_status.config(text="✗ yt-dlp missing", fg=RED)
                    self._log_line("✗ yt-dlp not found. Install it:  pip install yt-dlp", "err")
        except thread_queue.Empty:
            pass
        self.after(80, self._drain_ui_queue)


if __name__ == "__main__":
    app = YtdlpDeck()
    app.mainloop()