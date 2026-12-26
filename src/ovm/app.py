"""Main window: the Deck — file browser, download queue, dupe finder,
batch renamer — plus the launcher for the Multiplay video wall."""

import json
import os
import re
import shutil
import subprocess
import threading
import queue as thread_queue
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from datetime import datetime

from . import APP_NAME, __version__
from .theme import (AMBER, BG, BG_FIELD, BG_PANEL, BG_RAISED, CREAM, DIM, DIMMER,
                    DUPE_COLORS, EMBER, FONT_MONO, FONT_MONO_B, FONT_MONO_S,
                    FONT_TITLE, GREEN, MAGENTA, RED, SASH)
from .util import (IS_WINDOWS, SUBPROC_FLAGS, Settings, human_size, open_path,
                   resource_path, self_command)
from .downloader import (DL_RE, FORMAT_PRESETS, ActiveDownloads, build_cmd,
                         canonical_url, kill_tree, known_entry, lookup_cmd,
                         parse_lookup, preset_exts, rate_to_bytes, skip_options,
                         update_ytdlp, ytdlp_cmd, ytdlp_version)
from .dupes import (CACHE_FILE, CACHE_MAX_ENTRIES, LEGACY_CACHE_FILE, MEDIA_EXTS,
                    SCAN_WORKERS, cache_key, find_dupe_groups, frame_hashes,
                    probe_media, send_to_trash)


class MainWindow(tk.Tk):
    def __init__(self, smoke=False):
        super().__init__()
        self.smoke = smoke
        self.settings = Settings()
        self.title(f"{APP_NAME} {__version__}")
        self.geometry(self.settings.get("geometry") or "1180x800")
        try:
            self.iconbitmap(default=resource_path("assets", "icon.ico"))
        except Exception:
            pass
        self.minsize(920, 640)
        self.configure(bg=BG)

        st = self.settings
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        wd = st.get("workdir") or default_dir
        self.workdir = tk.StringVar(value=wd if os.path.isdir(wd) else default_dir)
        fmt = st.get("format")
        self.format_choice = tk.StringVar(value=fmt if fmt in FORMAT_PRESETS else list(FORMAT_PRESETS)[0])
        self.playlist_mode = tk.BooleanVar(value=bool(st.get("playlists", False)))
        self.embed_thumb = tk.BooleanVar(value=bool(st.get("embed_thumb", False)))
        self.parallel_jobs = tk.StringVar(value=str(st.get("parallel", "1")))
        self.mark_dupes = tk.BooleanVar(value=False)
        self.last_dupes = None       # results of the most recent dupe scan
        self.relabel_template = tk.StringVar(value=st.get("relabel_template", "Summer Vacation #[increment]"))
        self.relabel_start = tk.StringVar(value=str(st.get("relabel_start", "1")))
        self.relabel_pad = tk.StringVar(value=str(st.get("relabel_pad", "0")))
        self.relabel_order = tk.StringVar(value=st.get("relabel_order", "name"))

        self.job_queue = []          # list of dicts: {url, status, iid}
        self.worker = None
        self.jobs_lock = threading.Lock()
        self.procs = {}              # iid -> Popen of running jobs
        self.procs_lock = threading.Lock()
        self.active = ActiveDownloads()   # what the running jobs are fetching
        self.stop_requested = False
        self.updating = False
        self.job_speeds = {}         # iid -> bytes/s of currently running jobs
        self.media_cache = self._load_cache()  # "path|size|mtime" -> media info
        self.cache_folder = None     # last scanned folder: the only one saved
        self.cache_lock = threading.Lock()     # guards cache file writes
        self.scan_token = 0          # invalidates stale dupe scans
        self.ui_queue = thread_queue.Queue()

        self._build_styles()
        self._build_ui()
        self._refresh_files()
        self._check_ytdlp()
        self.after(80, self._drain_ui_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if smoke:
            self.after(1500, self._smoke_check)

    # ------------------------------------------------------------ lifecycle
    def _save_settings(self):
        st = self.settings
        st.set("workdir", self.workdir.get())
        st.set("format", self.format_choice.get())
        st.set("playlists", self.playlist_mode.get())
        st.set("embed_thumb", self.embed_thumb.get())
        st.set("parallel", self.parallel_jobs.get())
        st.set("relabel_template", self.relabel_template.get())
        st.set("relabel_start", self.relabel_start.get())
        st.set("relabel_pad", self.relabel_pad.get())
        st.set("relabel_order", self.relabel_order.get())
        if self.state() == "normal":
            st.set("geometry", self.geometry())
        st.save()

    def _on_close(self):
        if self.worker and self.worker.is_alive():
            if not self._confirm("QUIT", "Downloads are still running. Stop them and quit?"):
                return
            self._stop()
        if not self.smoke:
            self._save_settings()
        self.destroy()

    def _smoke_check(self):
        """Used by the automatic build check: the window came up, the
        player page is bundled, then quit cleanly."""
        self.update_idletasks()
        b = self.batch_btn
        batch_visible = self.winfo_containing(
            b.winfo_rootx() + b.winfo_width() // 2,
            b.winfo_rooty() + b.winfo_height() - 2) is b
        ok = (self.winfo_exists() and self.file_tree.winfo_ismapped()
              and batch_visible
              and os.path.isfile(resource_path("player", "web", "multiplay.html")))
        print(f"main smoke: ok={bool(ok)} batch_visible={batch_visible}", flush=True)
        self.smoke_ok = bool(ok)
        self.destroy()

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
        tk.Label(head, text=" ONLINE VIDEO MANAGER", font=FONT_TITLE, bg=BG,
                 fg=AMBER).pack(side="left")
        tk.Label(head, text=f"  v{__version__} ~ download · sort · play ~",
                 font=FONT_MONO_S, bg=BG, fg=DIM).pack(side="left", pady=(6, 0))
        self.update_btn = self._neon_button(head, "⟳ UPDATE YT-DLP",
                                            self._update_ytdlp, color=EMBER)
        self.update_btn.pack(side="right")
        self._neon_button(head, "▶ MULTIPLAY", self._open_player,
                          color=MAGENTA, big=True).pack(side="right", padx=(0, 10))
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
        self._neon_button(row, "▶ PLAY FOLDER", self._open_player,
                          color=MAGENTA).pack(side="left", padx=(6, 0))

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
        self.vpaned = tk.PanedWindow(self, orient="vertical", bg=SASH,
                                     sashwidth=6, sashpad=0, bd=0,
                                     relief="flat", opaqueresize=True)
        self.vpaned.pack(fill="both", expand=True, padx=14, pady=2)
        self.hpaned = tk.PanedWindow(self.vpaned, orient="horizontal",
                                     bg=SASH, sashwidth=6, sashpad=0,
                                     bd=0, relief="flat", opaqueresize=True)

        # left — file browser
        files_outer, files = self._panel(self.hpaned, "DIRECTORY CONTENTS", "◈")
        self.hpaned.add(files_outer, minsize=230, stretch="always")
        # footer and command rows, from the bottom up (see the queue panel)
        foot = tk.Frame(files, bg=BG_PANEL)
        foot.pack(side="bottom", fill="x", padx=12, pady=(0, 8))
        self.file_count_lbl = tk.Label(foot, text="", font=FONT_MONO_S,
                                       bg=BG_PANEL, fg=DIM, anchor="w")
        self.file_count_lbl.pack(side="left", fill="x", expand=True)
        cmd2 = tk.Frame(files, bg=BG_PANEL)
        cmd2.pack(side="bottom", fill="x", padx=10, pady=(0, 4))
        self._neon_button(cmd2, "# RELABEL", self._relabel,
                          color=GREEN).pack(side="left", padx=(76, 0))
        self._neon_button(cmd2, "⚙", self._relabel_settings).pack(side="left",
                                                                  padx=(3, 0))
        self._neon_button(cmd2, "⌫ CACHE", self._clear_cache,
                          color=DIM).pack(side="right")
        cmd = tk.Frame(files, bg=BG_PANEL)
        cmd.pack(side="bottom", fill="x", padx=10, pady=(2, 2))
        tk.Label(cmd, text="≫ COMMANDS", font=FONT_MONO_S, bg=BG_PANEL,
                 fg=MAGENTA).pack(side="left")
        self.dupe_btn = self._neon_button(cmd, "⧉ MARK DUPES", self._toggle_dupes)
        self.dupe_btn.pack(side="left", padx=(10, 0))
        self._neon_button(cmd, "✂ DELETE DUPES", self._delete_dupes,
                          color=RED).pack(side="left", padx=(6, 0))
        self._neon_button(cmd, "✕ NOT DUPES", self._ignore_selected,
                          color=EMBER).pack(side="left", padx=(6, 0))
        tree_wrap = tk.Frame(files, bg=BG_PANEL)
        tree_wrap.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.file_tree = ttk.Treeview(tree_wrap, style="Deck.Treeview",
                                      columns=("size", "modified"),
                                      show="tree headings", height=3, selectmode="browse")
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
        # buttons go in before the list: when space is short the list shrinks,
        # not the buttons
        qbtns = tk.Frame(q, bg=BG_PANEL)
        qbtns.pack(side="bottom", fill="x", padx=10, pady=(0, 10))
        self.batch_btn = self._neon_button(qbtns, "▶▶ RUN BATCH", self._run_batch,
                                           color=GREEN, big=True)
        self.batch_btn.pack(side="left")
        self.stop_btn = self._neon_button(qbtns, "■ STOP", self._stop, color=RED)
        self.stop_btn.pack(side="left", padx=(8, 0))
        self._neon_button(qbtns, "REMOVE SEL", self._remove_selected,
                          color=EMBER).pack(side="right", padx=(6, 0))
        self._neon_button(qbtns, "CLEAR DONE", self._clear_done,
                          color=EMBER).pack(side="right")
        q_wrap = tk.Frame(q, bg=BG_PANEL)
        q_wrap.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self.queue_tree = ttk.Treeview(q_wrap, style="Deck.Treeview",
                                       columns=("progress", "speed", "eta", "status"),
                                       show="tree headings", height=3,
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

        # never let the log pane slide over the panels above it
        self.update_idletasks()
        top = self.hpaned.winfo_reqheight()
        self.vpaned.paneconfigure(self.hpaned, minsize=top)
        fixed = (head.winfo_reqheight() + 18 + wd_outer.winfo_reqheight() + 12
                 + status.winfo_reqheight() + 4)
        self.minsize(920, max(640, fixed + top + 6 + 80))

        self._log_line(f"▚▚ {APP_NAME} {__version__} online. warm synth hacker mode engaged.", "mag")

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
        return ytdlp_cmd()

    def _check_ytdlp(self):
        def work():
            cmd = self._ytdlp_cmd()
            if cmd:
                try:
                    ver = ytdlp_version(cmd)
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
        open_path(d)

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
            src = CACHE_FILE if os.path.exists(CACHE_FILE) else LEGACY_CACHE_FILE
            with open(src, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {}
            self.ignored_pairs = {tuple(x) for x in data.pop("_ignored", [])
                                  if isinstance(x, list) and len(x) == 3}
            return data
        except Exception:
            return {}

    def _save_cache(self):
        """Save the scan results of the last scanned folder, and only those;
        other folders are remembered just until the app closes."""
        try:
            with self.cache_lock:
                cache = self.media_cache
                if len(cache) > CACHE_MAX_ENTRIES:
                    # drop oldest-inserted entries (dict preserves insert order)
                    cache = dict(list(cache.items())[-CACHE_MAX_ENTRIES:])
                    self.media_cache = cache
                tmp = CACHE_FILE + ".tmp"
                out = {k: v for k, v in list(cache.items())
                       if os.path.dirname(k.rsplit("|", 2)[0]) == self.cache_folder}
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
                self.cache_folder = os.path.dirname(files[0][1])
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
        where = "the Recycle Bin" if IS_WINDOWS else "_OVM_TRASH"
        if not self._confirm("DELETE DUPES",
                             f"Send {len(victims)} file(s) ({human_size(total)}) "
                             f"to {where}?\n"
                             f"The smaller file of each ⧉ pair goes:\n\n{listing}"):
            self._log_line("✂ delete cancelled", "sys")
            return
        removed = 0
        for v, kept in victims:
            try:
                send_to_trash(os.path.join(d, v))
                removed += 1
                self._log_line(f"✂ trashed {v}  (kept: {kept})", "ok")
            except OSError as exc:
                self._log_line(f"✗ couldn't delete {v}: {exc}", "err")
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
                open_path(path)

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
    def _start_proc(self, iid, cmd, **kw):
        """Start yt-dlp for a job, registered so that STOP can end it."""
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", bufsize=1,
                                creationflags=SUBPROC_FLAGS, **kw)
        with self.procs_lock:
            self.procs[iid] = proc
        if self.stop_requested:     # STOP was pressed while it was starting
            kill_tree(proc)
        return proc

    def _list_entries(self, iid, base, url, playlists):
        """What a link contains, as (site, id) pairs."""
        entry = known_entry(url)
        if entry:
            return [entry]
        proc = self._start_proc(iid, lookup_cmd(base, url, playlists),
                                stderr=subprocess.DEVNULL)
        entries = parse_lookup(proc.stdout)
        proc.wait()
        return entries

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
            proc = None
            try:
                base = self._ytdlp_cmd() or ["yt-dlp"]
                folder = self.workdir.get()
                preset = self.format_choice.get()
                playlists = self.playlist_mode.get()
                entries = self._list_entries(job["iid"], base, job["url"], playlists)
                on_disk, elsewhere = self.active.claim(
                    job["iid"], folder, preset_exts(preset), entries)
                if on_disk:
                    self.ui_queue.put(("log", (f"↷ skipping {len(on_disk)} already in this folder", "hot")))
                if elsewhere:
                    self.ui_queue.put(("log", (f"↷ skipping {len(elsewhere)} another job is downloading", "hot")))
                skip = on_disk + elsewhere
                if (skip and len(skip) == len(set(entries))
                        and not self.stop_requested):
                    job["status"] = "done"
                    tally["done"] += 1
                    self.ui_queue.put(("job_status", (
                        job["iid"], "done",
                        "↷ duplicate" if elsewhere else "✓ have it")))
                    continue
                options = skip_options([vid for _, vid in skip])
                cmd = build_cmd(base, preset, folder, playlists,
                                self.embed_thumb.get(), job["url"], bool(options))
                proc = self._start_proc(job["iid"], cmd, stderr=subprocess.STDOUT,
                                        stdin=subprocess.PIPE if options
                                        else subprocess.DEVNULL)
                if options:
                    try:
                        with proc.stdin:
                            proc.stdin.write(options)
                    except OSError:
                        pass        # it ended early; the exit code says why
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
                self.ui_queue.put(("log", ("✗ yt-dlp not found — press ⟳ UPDATE YT-DLP to install it", "err")))
                return
            except Exception as exc:
                job["status"] = "error"
                tally["err"] += 1
                self.ui_queue.put(("job_status", (job["iid"], "error", "✗ error")))
                self.ui_queue.put(("log", (f"✗ {exc}", "err")))
            finally:
                if proc:
                    kill_tree(proc)     # only still alive after an error above
                with self.procs_lock:
                    self.procs.pop(job["iid"], None)
                self.active.release(job["iid"])
            self.ui_queue.put(("refresh_files", None))

    def _stop(self):
        if not (self.worker and self.worker.is_alive()):
            self._log_line("nothing running", "sys")
            return
        self.stop_requested = True
        with self.procs_lock:
            procs = list(self.procs.values())
        for proc in procs:
            kill_tree(proc)
        self._log_line("■ stop requested…", "err")

    # ------------------------------------------------------------ multiplay
    def _open_player(self):
        d = self.workdir.get()
        if not os.path.isdir(d):
            self._log_line("✗ working directory does not exist", "err")
            return
        try:
            subprocess.Popen(self_command("--multiplay", d))
            self._log_line(f"▶ MULTIPLAY wall opened on {d}", "mag")
        except Exception as exc:
            self._log_line(f"✗ couldn't start the player: {exc}", "err")

    # ---------------------------------------------------------- self-update
    def _update_ytdlp(self):
        if self.updating:
            return
        if self.worker and self.worker.is_alive():
            self._log_line("✗ can't update while downloads are running", "err")
            return
        self.updating = True
        self.update_btn.config(state="disabled")
        self._log_line("⟳ updating yt-dlp (installs it if missing)…", "hot")

        def work():
            def log(text, tag="sys"):
                self.ui_queue.put(("log", (text, tag)))
            ok = update_ytdlp(log)
            log("✓ update finished — rechecking version" if ok
                else "✗ update failed — see log above", "ok" if ok else "err")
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
                    self._log_line("✗ yt-dlp not found — press ⟳ UPDATE YT-DLP to download it", "err")
        except thread_queue.Empty:
            pass
        self.after(80, self._drain_ui_queue)
