"""The download queue. Everything is held in memory and forgotten on quit."""

import itertools
import os
import shutil
import threading
import time
from urllib.parse import urlparse

from ..core import Cancelled, UserError
from ..core.jobs import error_dict
from . import have, tools
from .failures import WAIT, Failure
from .options import Options, safe_name
from .sites import METHOD_NAMES, PLAIN, Control, clean_url, join_parts

WAITING, RUNNING, PAUSED, DONE, FAILED = "waiting", "running", "paused", "done", "failed"
LONGEST_WAIT = 3600     # seconds between tries when a site refuses
TRIES = 8               # waits in a row before giving up on a site
PACE = 12               # seconds between videos of a site that has refused before
SPARE = 500_000_000     # bytes to leave free on the disk
EMPTY_ENTRY = {"id": None, "site": None, "title": None, "duration": None, "uploader": None,
               "thumb": None, "live": False, "state": "new", "path": None}


def host_of(item):
    return urlparse(item.entry["url"]).hostname


class Hold:
    """A site that needs a rest: nothing is asked of it until `until`."""

    def __init__(self):
        self.until, self.tries, self.pace, self.why = 0, 0, 0, ""


def summary(counts):
    parts = [f"{counts['new']} new", f"{counts['have']} already here"]
    if counts["probably"]:
        parts.append(f"{counts['probably']} probably here")
    return ", ".join(parts)


class Item:
    def __init__(self, iid, entry, options, group=None, group_title=None):
        self.id, self.entry, self.options = iid, entry, options
        self.group, self.group_title = group, group_title
        self.state = WAITING
        self.percent = self.speed = self.eta = self.size = self.error = self.path = None
        self.text = ""
        self.method = PLAIN
        self.counts = None
        self.probably = []          # playlist entries left out as "probably here"
        self.parts = []             # files being written, to finish a live recording
        self.control = None
        self.intent = None          # what a stopped run should become
        self.listed = bool(entry.get("site"))       # came from a list, so it's one video
        self.told = 0

    def key(self):
        e, o = self.entry, self.options
        what = (e.get("site"), str(e["id"])) if e.get("site") and e.get("id") else e["url"]
        return (what, os.path.normcase(o.folder), o.preset, o.format_id, o.start, o.end)

    def to_dict(self):
        e = self.entry
        return {"id": self.id, "url": e["url"], "title": e.get("title") or e["url"],
                "thumb": e.get("thumb"), "state": self.state, "percent": self.percent,
                "speed": self.speed, "eta": self.eta, "size": self.size, "text": self.text,
                "error": self.error, "path": self.path, "group": self.group,
                "group_title": self.group_title, "method": METHOD_NAMES[self.method],
                "live": bool(e.get("live")), "counts": self.counts, "probably": self.probably,
                "can_finish": self.state == RUNNING and bool(e.get("live"))}


class Queue:
    def __init__(self, app, sites):
        self.app, self.sites = app, sites
        self._items = []
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._running = False
        self._workers = 0
        self._closed = False
        self._holds = {}            # host -> Hold
        self._notice = None         # why the queue stopped or is waiting
        self._later = {}            # video -> look-alike files, to compare on its turn
        self._claimed = set()       # files that already stand for a video

    # -------------------------------------------------------------- telling
    def snapshot(self):
        with self._lock:
            return {"items": [i.to_dict() for i in self._items], "running": self._running,
                    "notice": self._notice}

    def _tell_queue(self):
        self.app.emit("downloads.queue", self.snapshot())

    def _tell(self, item, now=True):
        t = time.monotonic()
        if now or t - item.told >= 0.25:
            item.told = t
            self.app.emit("downloads.item", item.to_dict())

    def _find(self, ids):
        wanted = set(ids)
        return [i for i in self._items if i.id in wanted]

    # ------------------------------------------------------------- commands
    def add(self, entries, options):
        o = Options.make(options, self.app.get_settings(), self.app.workdir)
        with self._lock:
            out = self._insert([self._entry(e) for e in entries], o)
        self._tell_queue()
        return [i.to_dict() for i in out]

    @staticmethod
    def _entry(e):
        if isinstance(e, str):
            e = {"url": e}
        if not isinstance(e, dict) or not str(e.get("url") or "").lower().startswith(
                ("http://", "https://")):
            raise UserError("That isn't a web link.", "bad_link",
                            str(e.get("url") if isinstance(e, dict) else e))
        return dict(EMPTY_ENTRY, **dict(e, url=clean_url(e["url"])))

    def _insert(self, entries, o, at=None, group=None, title=None):
        """Add entries that aren't waiting or running already."""
        taken = {i.key(): i for i in self._items if i.state in (WAITING, RUNNING, PAUSED)}
        out, fresh = [], []
        for e in entries:
            item = Item(f"d{next(self._ids)}", e, o, group, title)
            same = taken.get(item.key())
            if same is None:
                taken[item.key()] = item
                fresh.append(item)
            out.append(same or item)
        at = len(self._items) if at is None else at
        self._items[at:at] = fresh
        self._wake.notify_all()
        return list(dict.fromkeys(out))

    def start(self):
        with self._lock:
            if self._closed:
                return
            self._running, self._notice = True, None
            for h in self._holds.values():      # the person wants to try now
                h.until = 0
            self._staff()
            self._wake.notify_all()
        self._tell_queue()

    def _staff(self):
        try:
            wanted = max(1, min(6, int(self.app.get_settings().get("parallel") or 2)))
        except (TypeError, ValueError):
            wanted = 2
        while self._workers < wanted:
            self._workers += 1
            threading.Thread(target=self._work, args=(self._workers,), daemon=True).start()
        self._limit = wanted

    def stop(self):
        """Stop everything. What was running waits, and carries on from where
        it was the next time."""
        with self._lock:
            self._running = False
            running = [i for i in self._items if i.state == RUNNING]
        self._halt(running, WAITING)
        self._tell_queue()

    def pause(self, ids):
        with self._lock:
            items = self._find(ids)
            for i in items:
                if i.state == WAITING:
                    i.state, i.text = PAUSED, "Paused"
        self._halt([i for i in items if i.state == RUNNING], PAUSED)
        self._tell_queue()

    def resume(self, ids):
        with self._lock:
            for i in self._find(ids):
                if i.state == PAUSED:
                    i.state, i.text = WAITING, ""
                elif i.state == RUNNING and i.intent == PAUSED:
                    i.intent = WAITING
        self.start()

    def retry(self, ids, options=None):
        with self._lock:
            for i in self._find(ids):
                if i.state == FAILED:
                    if options:
                        values = dict(vars(i.options), **options)
                        i.options = Options.make(values)
                    i.state, i.error, i.text, i.percent = WAITING, None, "", None
        self.start()

    def caught(self, page, media, title):
        """A page's video was found by playing it. Its failed item gets it, or
        a new one if there is none. Returns the Item."""
        title = title.strip() or safe_name(page.split("://", 1)[-1])
        entry = dict(EMPTY_ENTRY, url=media, title=title, name=safe_name(title), referer=page)
        with self._lock:
            item = next((i for i in self._items if i.state == FAILED and i.entry["url"] == page), None)
            if item is None:
                options = Options.make({}, self.app.get_settings(), self.app.workdir)
                item = Item(f"d{next(self._ids)}", entry, options)
                self._items.append(item)
            item.entry, item.listed = entry, True
            item.state, item.error, item.text = WAITING, None, ""
        self.start()
        return item.to_dict()

    def finish(self, ids):
        """Stop a live recording and keep what was recorded."""
        with self._lock:
            items = [i for i in self._find(ids) if i.state == RUNNING and i.entry.get("live")]
        if not items:
            raise UserError("Nothing is being recorded there.", "not_live")
        self._halt(items, "finish")

    def remove(self, ids):
        with self._lock:
            items = self._find(ids)
            self._items = [i for i in self._items if i not in items]
        self._halt([i for i in items if i.state == RUNNING], "gone")
        self._tell_queue()

    def reorder(self, ids):
        """Put these first to last in the given order; the rest keep theirs."""
        with self._lock:
            by_id = {i.id: i for i in self._items}
            wanted = [by_id[x] for x in dict.fromkeys(ids) if x in by_id]
            slots = iter(wanted)
            chosen = set(wanted)
            self._items = [next(slots) if i in chosen else i for i in self._items]
        self._tell_queue()

    def clear_done(self):
        with self._lock:
            self._items = [i for i in self._items if i.state != DONE]
        self._tell_queue()

    def close(self):
        with self._lock:
            self._closed, self._running = True, False
            running = [i for i in self._items if i.state == RUNNING]
            self._wake.notify_all()
        self._halt(running, WAITING)

    def busy(self):
        with self._lock:
            return any(i.state == RUNNING for i in self._items)

    @staticmethod
    def _halt(items, intent):
        for i in items:
            i.intent = intent
            if i.control:
                i.control.stop()

    # -------------------------------------------------------------- working
    def _work(self, number):
        while True:
            with self._lock:
                while True:
                    if self._closed or number > self._limit:
                        self._workers -= 1
                        return
                    item, pause = self._next() if self._running else (None, None)
                    if item:
                        break
                    if self._running and pause is None \
                            and not any(i.state == RUNNING for i in self._items):
                        self._running = False
                        ended = True
                    else:
                        ended = False
                    if ended:
                        self._tell_queue()
                    self._wake.wait(pause)
                item.state, item.intent, item.error = RUNNING, None, None
                item.text, item.control = "Starting", Control()
                item.parts = []
            self._tell(item)
            self._run(item)
            with self._lock:
                item.control = None
                self._wake.notify_all()
            self._tell(item)

    def _next(self):
        """The next item whose site isn't resting, or how long to wait."""
        now, soonest = time.time(), None
        for i in self._items:
            if i.state != WAITING:
                continue
            hold = self._holds.get(host_of(i))
            if hold is None or hold.until <= now:
                if hold and (hold.pace or hold.tries):
                    # one at a time until the site answers again
                    hold.until = now + (max(hold.pace, 5) if not hold.tries else 120)
                self._notice = None
                return i, None
            soonest = hold.until if soonest is None else min(soonest, hold.until)
        return None, None if soonest is None else max(0.05, soonest - now)

    def _rest(self, item, exc):
        """A failure that isn't about this video. True if it was put back to
        wait, so that the rest of the queue doesn't fail one by one."""
        code = getattr(exc, "code", None)
        with self._lock:
            if code == "no_space":
                self._running = False
                self._notice = "The disk is full. Make room, then start the queue again."
                item.text = "Waiting for room on the disk"
                others = [i for i in self._items if i.state == RUNNING and i is not item]
            elif code in WAIT:
                host = host_of(item)
                if not any(i.state == WAITING and host_of(i) == host for i in self._items):
                    return False
                hold = self._holds.setdefault(host, Hold())
                others = []
                if hold.tries and hold.until > time.time() + 125:
                    return True         # another download has just noticed the same
                hold.tries += 1
                if hold.tries > TRIES:
                    self._running, hold.tries = False, 0
                    self._notice = f"{exc.message} The queue was stopped after {TRIES} tries."
                    return True
                wait = min(LONGEST_WAIT, WAIT[code] * 2 ** (hold.tries - 1))
                hold.until = time.time() + wait
                if code != "network":
                    hold.pace = PACE
                at = time.strftime("%H:%M", time.localtime(hold.until))
                self._notice = f"{exc.message} The queue tries again at {at}."
                item.text = "Waiting for the site"
            else:
                return False
        self._halt(others, WAITING)
        return True

    def _run(self, item):
        try:
            self._download(item)
            state, error = DONE, None
            hold = self._holds.get(host_of(item))
            if hold and hold.tries:
                hold.tries, hold.until = 0, 0
        except Cancelled:
            state, error = self._stopped(item)
        except Exception as exc:
            if item.intent:
                state, error = self._stopped(item)
            elif self._rest(item, exc):
                with self._lock:
                    item.state, item.speed, item.eta = WAITING, None, None
                self._tell_queue()
                return
            else:
                state, error = FAILED, dict({"action": "retry"}, **error_dict(exc))
        with self._lock:
            item.speed = item.eta = None
            item.state, item.error = state, error
            if state == DONE:
                item.percent = 100.0
            elif state == FAILED:
                item.text = error["message"]
            elif state == PAUSED:
                if item.intent:
                    item.text = "Paused"
            else:
                item.text = ""

    def _stopped(self, item):
        if item.intent != "finish":
            return (item.intent if item.intent in (WAITING, PAUSED) else PAUSED), None
        try:
            item.path = self._keep_recording(item)
            item.text = "Recording saved"
            return DONE, None
        except UserError as exc:
            return FAILED, dict(exc.to_dict(), action="retry")

    def _keep_recording(self, item):
        parts = []
        for p in dict.fromkeys(item.parts):
            hit = next((x for x in (p + ".part", p) if os.path.isfile(x) and os.path.getsize(x)), None)
            if hit:
                parts.append(hit)
        if not parts:
            raise UserError("Nothing had been recorded yet.", "empty")
        name, ext = os.path.splitext(item.parts[0])
        name = have.FRAGMENT.sub("", name)
        ext = ext if ext in (".mp4", ".mkv", ".m4a") else ".mp4"
        path, n = name + ext, 2
        while os.path.exists(path):
            path, n = f"{name} ({n}){ext}", n + 1
        self._change(item, text="Finishing the recording")
        join_parts(parts, path)
        for p in parts:             # the recorder's own unfinished files
            if p != path:
                try:
                    os.remove(p)
                except OSError:
                    pass
        return path

    def _change(self, item, part=None, done_bytes=None, **values):
        with self._lock:
            if part:
                item.parts.append(part)
            steady = set(values) <= {"percent", "speed", "eta", "size", "text"} \
                and values.get("text") in (None, "Downloading")
            for k, v in values.items():
                setattr(item, k, v)
        if values:
            self._tell(item, now=not steady)

    # ------------------------------------------------------ one queue entry
    def _download(self, item):
        self._need_tools(item)
        o, e = item.options, item.entry
        if not item.listed:
            self._change(item, text="Looking at the link")
            found = self.sites.look(
                e["url"], item.control, o.sign_in, o.format_args(),
                say=lambda text: self._change(item, text=text))
            if found["kind"] in ("playlist", "channel"):
                return self._expand(item, found)
            with self._lock:
                item.entry = e = dict(found["entries"][0], url=e["url"], state=e["state"])
                item.listed = True
                # only now is it clear which video this is, and a playlist may
                # have brought the same one in the meantime
                twin = any(i is not item and i.state in (WAITING, RUNNING, PAUSED)
                           and i.key() == item.key() for i in self._items)
            self._tell(item)
            if twin:
                self._change(item, text="Already in the queue")
                return None

        folder = o.folder
        if o.own_folder:
            folder = os.path.join(folder, safe_name(e.get("list") or item.group_title
                                                    or e.get("uploader")))
            os.makedirs(folder, exist_ok=True)
        again = 0
        if not o.is_part and e.get("id"):
            here = have.ids_in(folder, o.file_types).get(str(e["id"]))
            if here and (e["state"] == "new" or e.get("check")) and not o.format_id:
                self._change(item, text="Already here", path=here)
                return None
            while here and os.path.exists(here):    # wanted again: give it its own name
                again += 1
                base, ext = os.path.splitext(here)
                here = f"{base} ({again + 1}){ext}" if again == 1 else \
                    f"{base[:base.rfind(' (')]} ({again + 1}){ext}"
        if e.get("check") and self._is_here(item):
            return None
        self._room(item, folder)
        if e.get("live"):
            self._change(item, text="Recording")
        path, method = self.sites.download(
            e, o, folder, item.control,
            lambda **values: self._change(item, **values), again)
        self._change(item, path=path, method=method, text="Done",
                     size=os.path.getsize(path) if os.path.isfile(path) else item.size)
        self.app.emit("folder.changed", folder)

    def _is_here(self, item):
        """The last check for a video that looks like some renamed files. It
        costs nothing extra, since downloading needs the same details."""
        e, o = item.entry, item.options
        files = self._later.get(self._later_key(o, e))
        if not files:
            return False
        self._change(item, text="Comparing with your files")
        info = self.sites.look(e["url"], item.control, o.sign_in, o.format_args())["info"]
        if not info:
            return False
        best = None
        for f in files:
            if f.path not in self._claimed:
                state, gap = have.compare(info, f, o.kind, o.converts_sound, self._extras(o))
                if state == have.HAVE and (best is None or gap < best[0]):
                    best = gap, f
        with self._lock:
            if best is None or best[1].path in self._claimed:
                return False
            self._claimed.add(best[1].path)
        self._change(item, text="Already here", path=best[1].path)
        return True

    @staticmethod
    def _later_key(o, e):
        return os.path.normcase(o.folder), o.kind, e.get("site"), str(e.get("id"))

    @staticmethod
    def _extras(o):
        return 2_000_000 if o.embed_thumb else have.EXTRAS

    def _room(self, item, folder):
        """Stop before the disk is full, not halfway through a video."""
        known = self.sites.info(item.entry["url"])
        info = known[0] if known else {}
        size = info.get("filesize") or info.get("filesize_approx") or 0
        # picture and sound are joined into a second copy
        need = size * (2 if len(info.get("requested_formats") or []) > 1 else 1) + SPARE
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            return
        if free < need:
            raise Failure("The disk is full.", "no_space", f"{free} bytes free, {need} needed")

    def _expand(self, item, found):
        """A plain link turned out to be a playlist: queue its new videos."""
        o = item.options
        self._change(item, text="Checking your folder")
        with self._lock:
            item.entry = dict(item.entry, title=found["title"])
        counts = self.compare(found, o, item.control, lambda done, total: self._change(
            item, text=f"Checking {done} of {total} with the site",
            percent=100 * done / total))
        new = [e for e in found["entries"] if e["state"] == "new"]
        with self._lock:
            if item not in self._items:
                return
            self._insert(new, o, self._items.index(item) + 1, item.id, found["title"])
            item.counts = counts
            item.probably = [e for e in found["entries"] if e["state"] == "probably"]
            item.text = summary(counts)
        self._tell_queue()

    def compare(self, found, o, control, progress=None):
        """Fill in state and path of the entries. Returns the counts."""
        entries = found["entries"]
        files = have.local_files(o.folder, control)
        control.check()
        if len(entries) == 1 and found.get("info"):
            ask = lambda items: {items[0][0]: found["info"]}        # noqa: E731
        else:
            ask = lambda items: self.sites.details(                  # noqa: E731
                items, control, o.sign_in, progress)
        counts, later = {"new": 0, "have": 0, "probably": 0}, {}
        got = have.match(entries, files, o.kind, ask, o.converts_sound, o.file_types,
                         self._extras(o), later)
        with self._lock:
            self._claimed.update(path for state, path in got if state == have.HAVE)
            for n, (e, (state, path)) in enumerate(zip(entries, got)):
                e["state"], e["path"], e["check"] = state, path, n in later
                counts[state] += 1
                if n in later:
                    self._later[self._later_key(o, e)] = later[n]
        return counts

    def _need_tools(self, item):
        for name in tools.missing(["yt-dlp", "ffmpeg", "deno"]):
            def progress(done, total, name=name):
                item.control.check()
                self._change(item, text=f"Getting {name}",
                             percent=100 * done / total if total else None)
            try:
                tools.install(name, progress)
            except UserError:
                if name == "yt-dlp":
                    raise
                # the others are only needed by some videos; say so if one fails
        self._change(item, percent=None)
