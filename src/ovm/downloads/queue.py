"""The download queue. Everything is held in memory and forgotten on quit."""

import itertools
import os
import shutil
import threading
import time
from urllib.parse import urlparse

from ..core import Cancelled, UserError
from ..core.jobs import error_dict
from . import compare, have, tools
from .failures import WAIT, Failure
from .options import Options, safe_name
from .sites import METHOD_NAMES, PLAIN, Control, Several, Taken, address, clean_url, join_parts

WAITING, RUNNING, PAUSED, DONE, FAILED = "waiting", "running", "paused", "done", "failed"
LONGEST_WAIT = 3600     # seconds between tries when a site refuses
TRIES = 8               # waits in a row before giving up on a site
PACE = 12               # seconds between videos of a site that has refused before
AT_ONCE = 40            # videos compared straight away; more than that go through the queue
PROBE = 60              # videos spread over a long list to see if comparing works at all
BATCH = 40              # videos asked about per run of the downloader
SPARE = 500_000_000     # bytes to leave free on the disk
EMPTY_ENTRY = {"id": None, "site": None, "title": None, "duration": None, "uploader": None,
               "thumb": None, "live": False, "state": "new", "path": None}


def host_of(item):
    return urlparse(item.entry["url"]).hostname


class Hold:
    """A site that needs a rest: nothing is asked of it until `until`."""

    def __init__(self):
        self.until, self.tries, self.pace = 0, 0, 0
        self.row = 0            # connection failures since something last worked
        self.worked = 0         # when that was


def summary(counts):
    parts = [f"{counts['new']} new", f"{counts['have']} already here"]
    if counts.get("check"):
        parts.append(f"{counts['check']} to compare with your files")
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
        self.failed_at = 0          # when the connection last failed on this one
        self.asked = 0              # times comparing got no answer about it
        self.depth = 0              # lists within lists that led here

    def key(self):
        o = self.options
        return (have.key(self.entry), os.path.normcase(o.folder), o.preset, o.format_id, o.start, o.end)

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
        self._comparers = {}        # (folder, kind) -> Comparer
        self._checking = None       # Control of the comparing that is going on
        self._check = None          # its counts
        self._on_saved = []

    # -------------------------------------------------------------- telling
    def snapshot(self):
        with self._lock:
            return {"items": [i.to_dict() for i in self._items], "running": self._running,
                    "notice": self._notice, "check": self._check}

    def on_saved(self, fn):
        """fn(path, entry) after each finished download, on its thread. For
        the Folder tools, to mark what has just landed."""
        self._on_saved.append(fn)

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

    def _insert(self, entries, o, at=None, group=None, title=None, depth=0):
        """Add entries that aren't waiting or running already."""
        taken = {i.key(): i for i in self._items if i.state in (WAITING, RUNNING, PAUSED)}
        out, fresh = [], []
        for e in entries:
            item = Item(f"d{next(self._ids)}", e, o, group, title)
            item.depth = depth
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
        if not self._checking and any(self._to_check(i) for i in self._items):
            self._checking = Control()
            threading.Thread(target=self._compare_all, args=(self._checking,), daemon=True).start()

    def stop(self):
        """Stop everything. What was running waits, and carries on from where
        it was the next time."""
        with self._lock:
            self._running = False
            if self._checking:
                self._checking.stop()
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
            if self._checking:
                self._checking.stop()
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
        # one that failed goes last, so that it can't hold up the others
        for i in sorted(self._items, key=lambda i: i.failed_at):
            if i.state != WAITING or self._to_check(i):
                continue
            c = self._comparers.get(self._place(i.options)) if i.entry.get("compared") else None
            if c and not c.settled:
                continue
            hold = self._holds.get(host_of(i))
            if hold is None or hold.until <= now:
                if hold and (hold.pace or hold.tries):
                    # one at a time until the site answers again
                    hold.until = now + (max(hold.pace, 5) if not hold.tries else 120)
                self._notice = None
                return i, None
            soonest = hold.until if soonest is None else min(soonest, hold.until)
        if soonest is None:
            return None, 60 if self._checking else None
        return None, max(0.05, soonest - now)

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
                others, now = [], time.time()
                if code == "network":
                    hold.row += 1
                    if item.failed_at and hold.worked > item.failed_at:
                        return False        # others worked, so it is this video
                if item.state == RUNNING:
                    item.failed_at = now
                if code == "network" and hold.row == 1 and not hold.tries:
                    item.text = "Trying again later"
                    return True             # see if another video works first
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

    def _worked(self, host):
        with self._lock:
            hold = self._holds.get(host)
            if hold:
                hold.row, hold.worked = 0, time.time()
                if hold.tries:
                    hold.tries, hold.until = 0, 0

    def _run(self, item):
        try:
            self._download(item)
            state, error = DONE, None
            self._worked(host_of(item))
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
            here = next(iter(have.find(folder, e, o.file_types)), None)
            if here and e["state"] in ("new", "check") and not o.format_id:
                self._change(item, text="Already here", path=here)
                return None
            while here and os.path.exists(here):    # wanted again: give it its own name
                again += 1
                base, ext = os.path.splitext(here)
                here = f"{base} ({again + 1}){ext}" if again == 1 else \
                    f"{base[:base.rfind(' (')]} ({again + 1}){ext}"
        self._room(item, folder)
        if e.get("live"):
            self._change(item, text="Recording")
        while True:
            try:
                paths, method = self.sites.download(
                    e, o, folder, item.control,
                    lambda **values: self._change(item, **values), again)
                break
            except Several:
                self._change(item, text="Looking at the list")
                found = self.sites.look(e["url"], item.control, o.sign_in, o.format_args(),
                                        say=lambda text: self._change(item, text=text))
                return self._expand(item, found)
            except Taken as exc:
                if o.is_part or self._is_this(str(exc), item):
                    self._change(item, text="Already here", path=str(exc))
                    return None
                again += 1
        path = paths[-1]
        self._change(item, path=path, method=method, text="Done",
                     size=os.path.getsize(path) if os.path.isfile(path) else item.size)
        for fn in self._on_saved:
            for p in paths:
                fn(p, dict(e))
        self.app.emit("folder.changed", folder)

    def _is_this(self, path, item):
        """Does a file that has the name of a new video hold that very video?
        If that can't be told, no: a second copy is better than a missing one."""
        o = item.options
        if item.entry["state"] not in ("new", "check") or o.converts_sound:
            return False
        known = self.sites.info(address(item.entry))
        files = [f for f in have.local_files(o.folder, item.control)
                 if os.path.normcase(f.path) == os.path.normcase(path)]
        if not known or not files:
            return False
        return compare.Comparer(files, o.kind).check(None, known[0])[0] == compare.HAVE

    @staticmethod
    def _place(o):
        return os.path.normcase(o.folder), o.kind

    def _to_check(self, item):
        if item.entry["state"] != "check" or item.options.is_part or item.options.converts_sound:
            return False
        c = self._comparers.get(self._place(item.options))
        return c is not None and not c.off

    def _compare_all(self, control):
        """Go through the waiting videos that may be among the renamed files.
        Several share one run of the downloader, which is far quicker than
        one each. What turns out to be new can be downloaded meanwhile."""
        done = {"done": 0, "have": 0, "new": 0, "unknown": 0}
        while True:
            with self._lock:
                todo = [i for i in self._items if i.state == WAITING and self._to_check(i)]
                if not (self._running and todo) or control.cancelled:
                    self._checking = self._check = None
                    self._wake.notify_all()
                    break
                first = todo[0]
                place, host = self._place(first.options), host_of(first)
                c = self._comparers[place]
                group = [i for i in todo if self._place(i.options) == place and host_of(i) == host]
                hold = self._holds.get(host)
                pause = hold.until - time.time() if hold else 0
                if not c.settled and len(group) > PROBE - c.checked > 0:
                    step = len(group) / (PROBE - c.checked)
                    group = [group[int(n * step)] for n in range(PROBE - c.checked)]
                batch = group[:BATCH]
                self._check = dict(done, total=done["done"] + len(todo), how=c.how())
            self.app.emit("downloads.check", self._check)
            if pause > 0:
                try:
                    control.wait(min(pause, 5))
                except Cancelled:
                    pass
                continue
            self._compare_batch(batch, c, control, done, len(todo))
            with self._lock:
                self._judge(c, len(todo) <= len(batch))
                self._wake.notify_all()
        self.app.emit("downloads.check", None)
        self._tell_queue()

    def _compare_batch(self, batch, c, control, done, left):
        by_id = {i.id: i for i in batch}
        o = batch[0].options
        total = done["done"] + left
        c.say = lambda text: self.app.emit("downloads.check", dict(done, total=total, text=text))

        def each(iid, info):
            control.check()
            item = by_id.pop(iid)
            self._worked(host_of(item))
            state, path = c.check(item.key()[0], info)
            with self._lock:
                done["done"] += 1
                done[state] += 1
                self._check = dict(done, total=total, how=c.how())
                if state == compare.HAVE:
                    item.state, item.text, item.path = DONE, "Already here", path
                    item.percent = 100.0
                elif item.state == WAITING:
                    item.text = "New" if state == compare.NEW else "Nothing to compare"
                item.entry = dict(item.entry, compared=True, state={
                    compare.HAVE: "have"}.get(state, "new"))
            self._tell(item)
            if done["done"] % 5 == 0:
                self.app.emit("downloads.check", self._check)
        why = None
        try:
            why = self.sites.details([(i.id, i.entry) for i in batch], control, each,
                                     o.sign_in, o.format_args())
        except Cancelled:
            return
        except Exception as exc:
            for item in by_id.values():
                item.asked += 1
            # one video that can't be reached doesn't mean that the site can't
            only_these = getattr(exc, "code", None) == "network" and (
                len(by_id) < len(batch) or batch[0].asked > 2)
            if not only_these and self._rest(batch[0], exc):
                self._tell_queue()
                return
            why = exc if isinstance(exc, Failure) else None
        with self._lock:        # the site has nothing on these; downloading will say why
            for item in by_id.values():
                item.entry = dict(item.entry, state="new", compared=True)
                item.text = "Nothing to compare"
            done["done"] += len(by_id)
            done["unknown"] += len(by_id)
            c.missed(len(by_id), why)

    def _judge(self, c, last):
        """After a first sample: is comparing any use on this site?"""
        if c.settled or not last and c.checked < PROBE:
            return
        c.settled = True
        if c.matched or c.checked < PROBE:
            return
        self._running = False
        if c.unknown * 2 > c.checked:
            c.off = True
            self._notice = ("This site gives nothing to compare your renamed files with. "
                            + (f"The reason it gave: {c.why.message} " if c.why else "") +
                            "Start again to download everything on the list.")
        else:
            self._notice = (f"None of {c.checked} videos from across the list match a file here. "
                            "Start again to go on.")

    def _room(self, item, folder):
        """Stop before the disk is full, not halfway through a video."""
        known = self.sites.info(address(item.entry))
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
        if item.depth >= 3:
            raise Failure("This link leads from one list to the next without end.", "unsupported")
        self._change(item, text="Checking your folder")
        with self._lock:
            item.entry = dict(item.entry, title=found["title"])
        counts = self.compare(found, o, item.control, lambda done, total: self._change(
            item, text=f"Checking {done} of {total} with the site",
            percent=100 * done / total))
        new = [e for e in found["entries"] if e["state"] in ("new", "check")]
        with self._lock:
            if item not in self._items:
                return
            self._insert(new, o, self._items.index(item) + 1, item.id, found["title"],
                         item.depth + 1)
            item.counts = counts
            item.probably = [e for e in found["entries"] if e["state"] == "probably"]
            item.text = summary(counts)
            self._staff()
        self._tell_queue()
        if found.get("incomplete"):     # what was found is queued; trying again gets the rest
            raise Failure(found["incomplete"], "incomplete")

    def compare(self, found, o, control, progress=None):
        """Fill in state and path of the entries. Returns the counts."""
        entries = found["entries"]
        got, left = have.match(entries, have.local_files(o.folder, control), o.kind, o.file_types)
        control.check()
        for e, (state, path) in zip(entries, got):
            e["state"], e["path"] = state, path
        todo = [e for e in entries if e["state"] == have.CHECK]
        if todo and o.converts_sound:       # re-encoded here, so no bytes to compare
            for e in todo:
                e["state"] = have.PROBABLY if len(left) >= len(todo) else have.NEW
        elif todo:
            c = compare.Comparer(left, o.kind)
            with self._lock:
                old = self._comparers.get(self._place(o))
                if old:                     # what was found out earlier still holds
                    here = {f.path for f in left}
                    c.known = {k: p for k, p in old.known.items() if p in here}
                    c.claimed = {p: k for k, p in c.known.items()}
                    c.fits, c.matched, c.by_bytes = old.fits, old.matched, old.by_bytes
                    c.settled, c.off = old.settled, old.off
                self._comparers[self._place(o)] = c
            for e in todo:
                path = c.known.get(have.key(e))
                if path:
                    e["state"], e["path"] = have.HAVE, path
            todo = [e for e in todo if e["state"] == have.CHECK]
            if len(todo) <= AT_ONCE:
                self._compare_now(todo, c, found, o, control, progress)
        counts = {"new": 0, "have": 0, "probably": 0, "check": 0}
        for e in entries:
            counts[e["state"]] += 1
        return counts

    def _compare_now(self, todo, c, found, o, control, progress):
        count = [0]

        def each(n, info):
            e = todo[n]
            state, path = c.check(have.key(e), info)
            e["state"] = have.PROBABLY if state == compare.UNKNOWN else state
            e["path"] = path
            count[0] += 1
            if progress:
                progress(count[0], len(todo))
        if found.get("info") and len(todo) == 1:
            each(0, found["info"])
            return
        try:
            self.sites.details(list(enumerate(todo)), control, each, o.sign_in, o.format_args())
        except UserError:
            pass            # the site refuses; what it didn't tell stays unsure
        for e in todo:
            if e["state"] == have.CHECK:
                e["state"] = have.PROBABLY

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
