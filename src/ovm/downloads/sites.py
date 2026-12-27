"""Talk to the sites through the helper programs: list what a link holds, and
download one video. When one method fails the next is tried:

    plain     yt-dlp
    browser   yt-dlp, making the connection look like a normal browser's
    sign_in   yt-dlp with the person's sign-in, only if they chose that
    second    gallery-dl, which knows other sites

Nothing here gets around copy protection: that ends the attempt at once.
"""

import collections
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlparse

from ..core import Cancelled, UserError
from ..core.media import VIDEO_EXTS, find_tool
from ..util import SUBPROC_FLAGS
from . import have, tools
from .failures import FINAL, NEEDS_SIGN_IN, WAIT, Failure, explain
from .options import VIDEO, download_args, sign_in_args
from .proc import kill_tree, start

PLAIN, BROWSER, SIGN_IN, SECOND = "plain", "browser", "sign_in", "second"
METHOD_NAMES = {PLAIN: "", BROWSER: "browser look", SIGN_IN: "your sign-in",
                SECOND: "second downloader"}
INFO_LIFE = 20 * 60         # addresses in a video's details run out after a while
INFO_KEEP = 40              # details are big, so only the latest are held
# Once a site says this, asking about the next video only makes it worse
REFUSED = re.compile(r"not a (?:ro)?bot|HTTP Error 429|try again later", re.I)
LIST_BEGINS = re.compile(r"\[download\] Downloading (?:playlist|multi_video): ")
GONE = {"[private video]", "[deleted video]", "[unavailable video]"}
PROGRESS = ("download:OVMP|%(progress.status)s|%(progress.downloaded_bytes)s|"
            "%(progress.total_bytes,progress.total_bytes_estimate)s|"
            "%(progress.speed)s|%(progress.eta)s|%(info.format_id)s")
STEPS = (("[Merger]", "Joining picture and sound"), ("[ExtractAudio]", "Saving the sound"),
         ("[VideoConvertor]", "Converting"), ("[EmbedThumbnail]", "Adding the picture"),
         ("[EmbedSubtitle]", "Adding subtitles"), ("[SplitChapters]", "Splitting into chapters"),
         ("[ModifyChapters]", "Removing sponsor segments"), ("[Fixup", "Finishing"))


class Several(Exception):
    """What was meant to be one video turned out to be a list."""


class Taken(Exception):
    """The name for the new file belongs to a file that was here before."""


class Control:
    """Lets another thread stop whatever is running for one item or job."""

    def __init__(self, cancelled=None):
        self._outer = cancelled or (lambda: False)
        self._procs = set()
        self._lock = threading.Lock()
        self.stopped = False

    @property
    def cancelled(self):
        return self.stopped or self._outer()

    def check(self):
        if self.cancelled:
            raise Cancelled()

    def add(self, proc):
        with self._lock:
            self._procs.add(proc)
        if self.cancelled:
            kill_tree(proc)

    def drop(self, proc):
        with self._lock:
            self._procs.discard(proc)

    def stop(self):
        self.stopped = True
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            kill_tree(p)

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check()
            time.sleep(0.1)


def clean_url(url):
    """One address per video or playlist, so the same thing can't be added
    twice. A YouTube link copied from inside a playlist stands for the whole
    playlist, except for YouTube's endless automatic mixes."""
    url = (url or "").strip()
    try:
        p = urlparse(url)
    except ValueError:
        return url
    host = (p.hostname or "").lower()
    if not re.search(r"(^|\.)(youtube\.com|youtu\.be)$", host):
        return url
    qs = parse_qs(p.query)
    lst = qs.get("list", [""])[0]
    if host.endswith("youtu.be"):
        vid = p.path.strip("/").split("/")[0]
    else:
        m = re.match(r"/(?:shorts|live|embed)/([\w-]{5,})", p.path)
        vid = qs.get("v", [""])[0] or (m.group(1) if m else "")
    if lst and not (vid and lst.startswith("RD")):
        return f"https://www.youtube.com/playlist?list={lst}"
    return f"https://www.youtube.com/watch?v={vid}" if vid else url


def entry_from(info):
    """The page's Entry for one line of yt-dlp's JSON."""
    thumbs = info.get("thumbnails") or []
    thumb = info.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
    if len(thumbs) > 1 and not info.get("thumbnail"):       # small is enough
        thumb = next((t["url"] for t in thumbs if (t.get("width") or 0) >= 300), thumb)
    listed = str(info.get("_type", "")).startswith("url")
    site = info.get("ie_key") if listed else info.get("extractor_key")
    return {"id": info.get("id"), "site": (site or "").lower() or None,
            "url": (info.get("url") if listed else None) or info.get("webpage_url")
            or info.get("original_url"),
            "title": info.get("title") or info.get("id"),
            "duration": info.get("duration"),
            "uploader": info.get("uploader") or info.get("channel") or info.get("playlist_uploader"),
            "thumb": thumb, "live": info.get("live_status") == "is_live" or bool(info.get("is_live")),
            "state": "new", "path": None}


def address(e):
    """Where a video's details are kept in memory. Several videos can share
    one page."""
    return f"{e['url']}#{e['number']}" if e.get("number") else e["url"]


class Sites:
    def __init__(self):
        self._temp = None
        self._lock = threading.Lock()
        self._works = {}            # host -> method that worked, this session
        self._infos = collections.OrderedDict()     # address -> (time, info, method)
        self._updated = False

    def close(self):
        with self._lock:
            temp, self._temp = self._temp, None
        if temp:
            shutil.rmtree(temp, ignore_errors=True)

    # ------------------------------------------------------------- yt-dlp
    def _scratch(self):
        """yt-dlp keeps YouTube's player script here, so each video doesn't
        fetch it again. Deleted when the app closes."""
        with self._lock:
            if not self._temp:
                self._temp = tempfile.mkdtemp(prefix="ovm-")
            return self._temp

    def base(self, method, sign_in):
        cmd = tools.command("yt-dlp")
        if not cmd:
            raise Failure("The download tools aren't installed yet.", "tools", "", "update_tools")
        cmd = cmd + ["--ignore-config", "--encoding", "utf-8", "--color", "never",
                     "--cache-dir", self._scratch(), "--socket-timeout", "20"]
        deno, node = find_tool("deno"), find_tool("node")
        if deno:
            cmd += ["--js-runtimes", f"deno:{deno}"]
        elif node:
            cmd += ["--js-runtimes", f"node:{node}"]
        ffmpeg = find_tool("ffmpeg")
        if ffmpeg:
            cmd += ["--ffmpeg-location", os.path.dirname(ffmpeg)]
        if method == BROWSER:
            cmd += ["--impersonate", ""]
        if sign_in and method == SIGN_IN:
            cmd += sign_in_args(sign_in)
        return cmd

    def _json_lines(self, cmd, control, text=None, each=None, give_up=None,
                    keep=True):
        """Run yt-dlp and return (its JSON lines, its error output). An error
        line that matches give_up ends it early."""
        control.check()
        proc = start(cmd, stdin=text is not None)
        control.add(proc)
        errors = []

        def read_errors():
            for line in proc.stderr:
                errors.append(line)
                if give_up and give_up.search(line):
                    kill_tree(proc)
        reader = threading.Thread(target=read_errors, daemon=True)
        reader.start()
        out = []
        try:
            if text is not None:
                _feed(proc, text)
            for line in proc.stdout:
                if line.startswith("{"):
                    try:
                        got = json.loads(line)
                    except ValueError:
                        continue
                    if keep:
                        out.append(got)
                    if each:
                        each(got)
            proc.wait()
            reader.join(5)
        finally:
            kill_tree(proc)
            control.drop(proc)
        control.check()
        return out, "".join(errors)

    # ------------------------------------------------- one method, then the next
    def methods(self, url, sign_in):
        order = [PLAIN, BROWSER] + ([SIGN_IN] if sign_in else []) + [SECOND]
        known = self._works.get(urlparse(url).hostname)
        if known in order:
            order.remove(known)
            order.insert(0, known)
        return order

    def works(self, url):
        """The method that worked for a site, this session."""
        return self._works.get(urlparse(url).hostname)

    def ladder(self, url, sign_in, attempt, control, say=None):
        """attempt(method) until one works. Raises the most useful Failure."""
        failures = []
        order = self.methods(url, sign_in)
        retried = False
        while order:
            control.check()
            method = order.pop(0)
            if say and failures and METHOD_NAMES[method]:
                say(f"Trying again with {METHOD_NAMES[method]}")
            try:
                result = attempt(method)
                host = urlparse(url).hostname
                if host:
                    self._works[host] = method
                return result, method
            except Failure as exc:
                failures.append(exc)
                code = exc.code
            if code in FINAL:
                break
            if code in NEEDS_SIGN_IN:
                order = [SIGN_IN] if SIGN_IN in order else []
            elif code == "network":
                if retried:
                    break
                retried = True
                control.wait(2)
                order.insert(0, method)
            elif code in ("tools", "unknown", "unsupported") and self._update_once(say):
                order.insert(0, method)
        vague = ("unknown", "unsupported", "blocked", "tools")
        raise next((f for f in failures if f.code not in vague), failures[0])

    def _update_once(self, say=None):
        """After a failure that new tools may fix, update yt-dlp, but only
        once per session. True if there is a newer one to try with."""
        with self._lock:
            if self._updated:
                return False
            self._updated = True
        before = tools.version("yt-dlp")
        if before and (tools.age_days(before) or 0) < 2:
            return False
        if say:
            say("Updating the download tools")
        try:
            tools.install("yt-dlp")
        except UserError:
            return False
        return tools.version("yt-dlp") != before

    # ---------------------------------------------------------------- look
    def look(self, url, control, sign_in=None, fmt=(), each=None, say=None):
        """What a link holds: {title, kind, url, entries, info, method, gone,
        incomplete}. `info` is the full detail when it is a single video, and
        `incomplete` a sentence when the site stopped partway through a list."""
        cached = self.info(url)
        if cached:
            return self._one(url, *cached)
        broken = []

        def listed(cmd):
            """Run it, and once more if the list broke off."""
            broken.clear()
            got, errors = self._json_lines(cmd, control, each=each)
            if got and _broke(errors) and explain(errors).code not in ("robot_check", "too_many"):
                if say:
                    say("The list stopped early, trying again")
                control.wait(3)
                again, problems = self._json_lines(cmd, control, each=each)
                if len(again) >= len(got):
                    got, errors = again, problems
            if got and _broke(errors):
                broken.append(explain(errors))
            return got, errors

        def attempt(method):
            if method == SECOND:
                return self._gallery_look(url, control)
            got, errors = listed(self.base(method, sign_in) + list(fmt)
                                 + ["-j", "--flat-playlist", "--ignore-no-formats-error", "--", url])
            if not got:
                raise explain(errors)
            if len(got) == 1 and not _usable(got[0]):
                raise explain(errors or "no video formats found")
            return got
        got, method = self.ladder(url, sign_in, attempt, control, say)
        if method == SECOND:
            return dict(got, method=method)
        first = got[0]
        if len(got) == 1 and not str(first.get("_type", "")).startswith("url") \
                and not first.get("playlist_id"):
            self.remember(url, first, method)
            return self._one(url, first, method)

        # A YouTube channel lists its tabs (videos, shorts, live) first
        tabs = [g["url"] for g in got if g.get("ie_key") == "YoutubeTab" and g.get("url")]
        if tabs and len(tabs) == len(got):
            got = listed(self.base(method, sign_in) + ["-j", "--flat-playlist", "--"] + tabs)[0] or got
        entries, seen, gone = [], set(), 0
        pages = collections.Counter(g.get("webpage_url") for g in got if _whole(g))
        for g in got:
            if str(g.get("title") or "").lower() in GONE:
                gone += 1
                continue
            e = entry_from(g)
            whole = _whole(g)
            if not e["url"] or e["url"] == url and not whole:       # a list that names itself
                continue
            if whole and (e["url"] == url or pages[e["url"]] > 1):  # one page, several videos
                e["number"] = g.get("playlist_index")
            key = have.key(e)
            if key not in seen:
                seen.add(key)
                entries.append(e)
                if whole and g.get("formats"):
                    self.remember(address(e), g, method)
        channel = bool(tabs) or bool(re.search(r"youtube\.com/(@|c/|channel/|user/)", url))
        name = first.get("playlist_channel") or first.get("playlist_uploader") \
            or first.get("channel")
        title = (name if channel else None) or first.get("playlist_title") \
            or first.get("playlist") or first.get("title") or url
        if not url.startswith("ytsearch"):
            for e in entries:
                e["list"] = title       # for "each playlist in its own folder"
        return {"kind": "channel" if channel else "playlist", "title": title, "url": url,
                "entries": entries, "info": None, "method": method, "gone": gone,
                "incomplete": f"The list stopped early, so only its first {len(entries)} videos "
                              f"are here. {broken[0].message}" if broken else None}

    def _one(self, url, info, method):
        e = entry_from(info)
        e["url"] = e["url"] or url
        return {"kind": "live" if e["live"] else "video", "title": e["title"], "url": url,
                "entries": [e], "info": info, "method": method, "gone": 0,
                "incomplete": None}

    def details(self, items, control, each, sign_in=None, fmt=(), workers=2):
        """Full details for several videos, (key, entry). each(key, info) is
        called from `workers` threads as they come in. Videos the site has
        nothing on are left out; a site that refuses raises its Failure. An
        entry that is itself a list gives only {"_type": "playlist"}. Returns
        {key: Failure} with why videos were left out, as far as that is known."""
        problems, reasons = [], {}

        def run(chunk):
            urls = {key: e["url"] for key, e in chunk}
            keys = {url: key for key, url in urls.items()}
            lists = set()
            answered = set()

            def got(info):
                listing = keys.get(info.get("playlist_webpage_url"))
                if listing is not None:         # not one video, but a whole list
                    if listing not in lists:
                        lists.add(listing)
                        answered.add(listing)
                        each(listing, {"_type": "playlist"})
                    return
                key = keys.get(info.get("original_url"))
                if key is not None and not info.get("playlist_id") \
                        and not str(info.get("_type") or "").startswith("url"):
                    answered.add(key)
                    self.remember(urls[key], info, method)
                    each(key, info)
            url = chunk[0][1]["url"]
            try:
                # the second downloader can't tell enough to compare, even
                # where it is the one that works for downloading
                for method in [m for m in self.methods(url, sign_in) if m != SECOND]:
                    errors = ask(method, urls, got)
                    why = explain(errors) if errors else None
                    if why and why.code in WAIT:
                        # they are asked about in this order
                        left = [(key, e) for key, e in chunk if key not in answered]
                        lines = [x for x in errors.splitlines() if "ERROR:" in x]
                        why.keys = [key for key, e in left if _about(e, lines)] or \
                            [key for key, e in left[:1]]
                        problems.append(why)
                        return
                    if answered:
                        self._works.setdefault(urlparse(url).hostname, method)
                        break
                left = [(key, e) for key, e in chunk if key not in answered]
                lines = [x for x in errors.splitlines() if "ERROR:" in x]
                for key, e in left:
                    own = _about(e, lines)
                    if own or why and len(left) == 1:
                        reasons[key] = explain("\n".join(own) or errors)
            except Exception as exc:
                problems.append(exc)

        def ask(method, urls, got):
            return self._json_lines(
                self.base(method, sign_in) + list(fmt)
                + ["-j", "--no-playlist", "--flat-playlist", "--ignore-errors",
                   "--ignore-no-formats-error", "-a", "-"],
                control, text="".join(u + "\n" for u in urls.values()),
                each=got, give_up=REFUSED, keep=False)[1]
        todo = []
        for key, e in items:
            known = self.info(address(e))
            if known:
                each(key, known[0])
            elif not e.get("number"):
                todo.append((key, e))
        threads = [threading.Thread(target=run, args=(todo[i::workers],), daemon=True)
                   for i in range(workers) if todo[i::workers]]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        control.check()
        if problems:
            raise problems[0]
        return reasons

    def again(self, entry, control, sign_in=None, fmt=()):
        """(details, why not) of a video that worked before, asked for anew."""
        with self._lock:
            self._infos.pop(address(entry), None)
        got = []
        try:
            if self.works(entry["url"]) == SECOND:
                found = self.look(entry["url"], control, sign_in, fmt)
                return (found.get("files") or [found["info"]])[0], None
            why = self.details([(0, entry)], control, lambda key, info: got.append(info), sign_in, fmt)
        except Failure as exc:
            return None, exc
        return (got[0], None) if got else (None, why.get(0))

    # ------------------------------------------------- details held in memory
    def info(self, url):
        with self._lock:
            hit = self._infos.get(url)
            if hit and time.time() - hit[0] < INFO_LIFE:
                return hit[1], hit[2]
            self._infos.pop(url, None)
        return None

    def remember(self, url, info, method):
        with self._lock:
            self._infos[url] = (time.time(), info, method)
            self._infos.move_to_end(url)
            while len(self._infos) > INFO_KEEP:
                self._infos.popitem(last=False)

    def forget(self, url):
        with self._lock:
            self._infos.pop(url, None)

    # ------------------------------------------------------------ download
    def download(self, entry, options, folder, control, report, again=0):
        """Download one video. report(**changes) gets percent, speed, eta,
        size, text and parts. Returns (paths, method): a page that only the
        second downloader knows can hold several videos."""
        url = entry["url"]

        def attempt(method):
            if method == SECOND:
                return self._gallery_get(entry, options, folder, control, report, again)
            return [self._ytdlp_get(entry, options, folder, control, report, again, method)]

        return self.ladder(url, options.sign_in, attempt, control,
                           lambda text: report(text=text))

    def _ytdlp_get(self, entry, options, folder, control, report, again, method):
        url = entry["url"]
        known = self.info(address(entry))
        info = known[0] if known and known[1] == method else None
        before = {os.path.normcase(n) for n in os.listdir(folder)}
        cmd = self.base(method, options.sign_in) + download_args(
            options, folder, again, entry.get("live"), entry.get("duration"), entry.get("name"))
        if entry.get("referer"):
            cmd += ["--referer", entry["referer"]]
        cmd += ["--no-playlist", "--newline", "--progress", "--no-quiet", "--no-simulate",
                "--progress-delta", "0.3", "--progress-template", PROGRESS,
                "--print", "after_move:OVMF|%(filepath)j"]
        # The details were just fetched, so hand them over instead of asking
        # the site again. yt-dlp falls back to the link if they have run out.
        if not info:        # 0: if this is a list after all, take nothing from it yet
            cmd += ["--playlist-items", str(entry.get("number") or 0)]
        cmd += ["--load-info-json", "-"] if info else ["--", url]
        proc = start(cmd, stdin=bool(info), merge=True)
        control.add(proc)
        tail = collections.deque(maxlen=60)
        meter, path = Meter(info, options), None
        try:
            if info:
                _feed(proc, json.dumps(info) + "\n")
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("OVMP|"):
                    change = meter.read(line)
                    if change:
                        report(**change)
                    continue
                if line.startswith("OVMF|"):
                    try:
                        path = json.loads(line[5:])
                    except ValueError:
                        pass
                    continue
                if not line:
                    continue
                if not entry.get("number") and LIST_BEGINS.match(line):
                    raise Several()
                tail.append(line)
                m = re.match(r"\[download\] Destination: (.+)", line)
                if m:
                    report(part=m.group(1))
                step = next((text for mark, text in STEPS if line.startswith(mark)), None)
                if step:
                    report(text=step, speed=None, eta=None)
            proc.wait()
        finally:
            kill_tree(proc)
            control.drop(proc)
        control.check()
        if proc.returncode or not path:
            self.forget(address(entry))
            raise explain("\n".join(tail))
        if os.path.normcase(os.path.basename(path)) in before:
            raise Taken(path)       # it saved nothing: another file has this name
        return path

    # ---------------------------------------------------------- gallery-dl
    def _gallery(self):
        cmd = tools.command("gallery-dl")
        if not cmd:
            try:
                tools.install("gallery-dl")
            except UserError as exc:
                raise Failure("The second downloader couldn't be installed.", "unknown",
                              exc.detail) from exc
            cmd = tools.command("gallery-dl")
        exts = ", ".join(repr(x[1:]) for x in sorted(VIDEO_EXTS))
        return cmd + ["--config-ignore", "-o", "cache.file=", "--no-colors",
                      "--filter", f"extension in ({exts},)"]

    def _gallery_look(self, url, control):
        control.check()
        proc = start(self._gallery() + ["-j", "--", url])
        control.add(proc)
        try:
            out, err = proc.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            raise Failure("The connection failed.", "network", "gallery-dl took too long",
                          "retry") from None
        finally:
            kill_tree(proc)
            control.drop(proc)
        control.check()
        try:
            messages = json.loads(out or "[]")
        except ValueError:
            messages = []
        files = [m for m in messages if isinstance(m, list) and len(m) == 3 and m[0] == 3
                 and "." + str(m[2].get("extension", "")).lower() in VIDEO_EXTS]
        if not files:
            raise explain(err or "No media found")
        meta = files[0][2]
        title = next((str(meta[k]) for k in ("title", "description", "content", "filename")
                      if meta.get(k)), url)[:150]
        e = {"id": str(meta.get("id") or meta.get("filename")), "url": url, "title": title,
             "site": meta.get("category"), "duration": None, "uploader": None, "thumb": None,
             "live": False, "state": "new", "path": None, "files": len(files)}
        return {"kind": "video", "title": title, "url": url, "entries": [e], "info": None,
                "gone": 0, "incomplete": None, "files": [
                    {"formats": [{"format_id": "file", "url": m[1], "ext": m[2].get("extension"),
                                  "http_headers": m[2].get("_http_headers") or {}}]} for m in files]}

    def _gallery_get(self, entry, options, folder, control, report, again):
        url = entry["url"]
        if options.kind != VIDEO or options.is_part:
            raise Failure("Only whole videos can be downloaded from this site.",
                          "unsupported", "", None)
        files = entry.get("files") or self._gallery_look(url, control)["entries"][0]["files"]
        # a post with several videos needs a name for each
        number = "{num|filename:? (/)/}" if files > 1 else f" ({again + 1})" if again else ""
        cmd = self._gallery() + ["-D", folder, "--no-mtime", "-f",
                                 "{title|filename:.150} [{id|filename}]" + number + ".{extension}"]
        if options.limit_rate:
            cmd += ["--limit-rate", str(options.limit_rate)]
        report(text="Downloading with the second downloader", percent=None)
        proc = start(cmd + ["--", url], merge=True)
        control.add(proc)
        paths, old, tail = {}, 0, collections.deque(maxlen=60)
        try:
            for line in proc.stdout:
                line = line.strip()
                path = line[2:] if line.startswith("# ") else line
                if os.path.isabs(path) and os.path.isfile(path):
                    old += line.startswith("# ") and path not in paths
                    paths[path] = True
                elif line:
                    tail.append(line)
            proc.wait()
        finally:
            kill_tree(proc)
            control.drop(proc)
        control.check()
        if proc.returncode or not paths:
            raise explain("\n".join(tail) or "No media found")
        if files == 1 and old:
            raise Taken(list(paths)[0])
        if len(paths) < files:
            raise Failure(f"Only {len(paths)} of the {files} videos on this page could be saved.",
                          "unknown", "\n".join(tail))
        return list(paths)


class Meter:
    """One steady percentage for a video whose picture and sound are
    downloaded one after the other."""

    def __init__(self, info, options):
        wanted = (info or {}).get("requested_formats") or ([info] if info else [])
        self.sizes = {f.get("format_id"): f.get("filesize") or f.get("filesize_approx")
                      for f in wanted}
        self.total = sum(self.sizes.values()) if self.sizes and all(self.sizes.values()) \
            and not options.is_part else None
        self.parts = max(1, len(wanted))
        self.seen = {}              # format -> (done, total)
        self.percent = 0

    def read(self, line):
        try:
            _, status, done, total, speed, eta, fmt = line.split("|", 6)
        except ValueError:
            return None
        done, total, speed, eta = (_float(x) for x in (done, total, speed, eta))
        if done is None:
            return None
        self.seen[fmt] = (done, total or self.sizes.get(fmt))
        got = sum(d for d, _ in self.seen.values())
        if self.total:
            percent = 100 * got / self.total
            size = self.total
            if speed:
                eta = max(0, self.total - got) / speed
        else:
            shares = [min(1, d / t) for d, t in self.seen.values() if t]
            percent = 100 * sum(shares) / max(self.parts, len(self.seen)) if shares else None
            size = sum(t or d for d, t in self.seen.values())
        if percent is not None:
            # estimates move about; the bar shouldn't go backwards
            percent = self.percent = round(max(self.percent, min(percent, 99.9)), 1)
        return {"percent": percent, "speed": speed, "eta": eta, "size": int(size),
                "text": "Downloading", "done_bytes": int(got)}


def _float(x):
    try:
        return float(x)
    except ValueError:
        return None


def _usable(info):
    """Has something to download, or is a list entry that points elsewhere."""
    return bool(info.get("formats") or info.get("url") or info.get("entries"))


def _whole(info):
    """The video itself, rather than a link to its page."""
    return not str(info.get("_type") or "video").startswith("url")


def _about(e, lines):
    """The error lines that are about this video."""
    vid = e.get("id") or e["url"].rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    return [x for x in lines if e["url"] in x or f" {vid}: " in x]


def _broke(errors):
    return bool(re.search(r"^ERROR:", errors, re.M))


def _feed(proc, text):
    try:
        with proc.stdin:
            proc.stdin.write(text)
    except OSError:
        pass            # it ended early; its output says why


def join_parts(parts, path):
    """Make a normal video from what a stopped live recording left behind."""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise UserError("ffmpeg is needed to finish the recording.", "tools")
    cmd = [ffmpeg, "-v", "error", "-n"]
    for p in parts:
        cmd += ["-i", p]
    for i in range(len(parts)):
        cmd += ["-map", f"{i}:v?", "-map", f"{i}:a?"]
    r = subprocess.run(cmd + ["-c", "copy", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                       creationflags=SUBPROC_FLAGS)
    if r.returncode or not os.path.isfile(path):
        raise UserError("The recording couldn't be finished.", "failed", r.stderr[-500:])
    return path
