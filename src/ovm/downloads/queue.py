"""The download queue. Everything is held in memory and forgotten on quit."""

import collections
import itertools
import os
import shutil
import threading
import time
from urllib.parse import urlparse

from ..core import Cancelled, UserError
from ..core.jobs import error_dict
from . import compare, have, tools
from .failures import FINAL, NEEDS_SIGN_IN, WAIT, Failure
from .options import VIDEO, Options, safe_name
from .sites import (METHOD_NAMES, PLAIN, SECOND, Control, Several, Taken, address, clean_url,
                    entry_from, join_parts)

WAITING, RUNNING, PAUSED, DONE, FAILED = "waiting", "running", "paused", "done", "failed"
UNSURE = "unsure"       # couldn't be compared, so it is only downloaded if the person says so
LONGEST_WAIT = 3600     # seconds between tries when a site refuses
TRIES = 8               # waits in a row before giving up on a site
PACE = 12               # seconds between videos of a site that has refused before
AT_ONCE = 40            # videos compared while looking at a list; longer ones wait for the queue
PROBE = 60              # videos spread over a long list to see if comparing works at all
HOPELESS = 5            # videos in a row that no method can read before the others aren't tried
BATCH = 40              # videos asked about per run of the downloader
SPARE = 500_000_000     # bytes to leave free on the disk
EMPTY_ENTRY = {"id": None, "site": None, "title": None, "duration": None, "uploader": None,
               "thumb": None, "live": False, "state": "new", "path": None}


def same_as(item):
    return f"Same video as “{item.entry.get('title') or item.entry['url']}”"


def host_of(item):
    return urlparse(item.entry["url"]).hostname


class Hold:
    """A site that needs a rest: nothing is asked of it until `until`."""

    def __init__(self):
        self.until, self.tries, self.pace = 0, 0, 0
        self.row = 0            # connection failures since something last worked
        self.worked = 0         # when that was
        self.good = None        # a video whose check worked
        self.blamed = False     # a refusal was put down to one video since then


class Sample:
    """How comparing goes with the videos of one site for one folder."""

    def __init__(self):
        self.seen = self.unsure = self.matched = 0
        self.hopeless = 0           # in a row, that couldn't even be looked at one by one
        self.judged = self.warned = False
        self.reasons = collections.Counter()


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
        self.checked = False        # compared with the folder and the queue
        self.allowed = False        # the person wants it without that
        self.twin = None            # the item that is the same video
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
        self._told = 0              # when they were last sent
        self._clear = False         # everything was checked, so downloads may start
        self._samples = {}          # (folder, kind, host) -> Sample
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
            if self._running:
                self._staff()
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
        taken = {i.key(): i for i in self._items if i.state in (WAITING, RUNNING, PAUSED, UNSURE)}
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
            if not self._running:
                self._clear = False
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
            threading.Thread(target=self._check_all, args=(self._checking,), daemon=True).start()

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
                    i.checked, i.asked, i.failed_at = i.allowed, 0, 0
        self.start()

    def allow(self, ids=None):
        """Download videos that couldn't be compared anyway."""
        with self._lock:
            for i in list(self._items) if ids is None else self._find(ids):
                if i.state != UNSURE:
                    continue
                i.state, i.text, i.checked, i.allowed = WAITING, "", True, True
                first = next((x for x in self._items if x.id == i.twin), None)
                if first and first.state == UNSURE:     # that one stays, so this one goes first
                    for t in self._items:
                        if t.twin == first.id:
                            t.twin = i.id
                    first.twin, i.twin = i.id, None
                elif first:
                    i.text = same_as(first)
            self._wake.notify_all()
        self._tell_queue()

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
            item.state, item.error, item.text, item.checked = WAITING, None, "", False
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
            gone = set(items)
            self._items = [i for i in self._items if i not in gone]
            for i in items:
                self._release(i)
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
            return bool(self._checking) or any(i.state == RUNNING for i in self._items)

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
                        self._sum_up()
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
        if not self._clear:         # nothing is downloaded before all of it was checked
            if self._checking:
                return None, 60
            self._clear = not any(self._to_check(i) for i in self._items)
        # one that failed goes last, so that it can't hold up the others
        for i in sorted(self._items, key=lambda i: i.failed_at):
            if i.state != WAITING or i.twin or self._to_check(i):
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
                if self._to_blame(item, hold, code):
                    return False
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

    @staticmethod
    def _to_blame(item, hold, code):
        """Is it this video, rather than the site? It is if others worked since
        it failed before. A site that is tired of the app refuses several in a
        row, so only one refusal at a time is put down to a video."""
        if not item.failed_at or hold.worked <= item.failed_at or code != "network" and hold.blamed:
            return False
        hold.blamed = code != "network"
        return True

    def _worked(self, host, good=None):
        with self._lock:
            hold = self._holds.setdefault(host, Hold()) if good else self._holds.get(host)
            if hold:
                hold.good = good or hold.good
                hold.row, hold.worked, hold.blamed = 0, time.time(), False
                if hold.tries:
                    hold.tries, hold.until = 0, 0

    def _run(self, item, work=None):
        try:
            state, error = (work or self._download)(item) or DONE, None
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
            if state in (DONE, FAILED):
                self._release(item)

    def _release(self, item):
        """An item has ended: what becomes of the ones that are the same video?"""
        twins = [i for i in self._items if i.twin == item.id]
        if item.state == DONE:
            for t in twins:
                t.twin, t.state, t.path, t.percent = None, DONE, item.path, 100.0
                t.text = same_as(item)
        elif twins:                 # the next one takes its place
            first = twins[0]
            first.twin = None
            if first.state == WAITING:
                first.text = ""
            for t in twins[1:]:
                t.twin = first.id
            c = self._comparers.get(self._place(first.options))
            if c:
                c.replace(first.key()[0], item.key()[0])
        for t in twins:
            self._tell(t)

    def _sum_up(self):
        """The queue is through. Say so if videos were left out."""
        left = [i for i in self._items if i.state == UNSURE]
        if left and not self._notice:
            self._notice = (f"{len(left):,} {'video' if len(left) == 1 else 'videos'} couldn't be "
                            "checked, so nothing was downloaded for them.")

    def _stopped(self, item):
        if item.intent != "finish":
            if item.intent in (WAITING, PAUSED):
                return item.intent, None
            return PAUSED if self._running else WAITING, None
        try:
            item.path = self._keep_recording(item)
            self._mark(item.path)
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
        if not item.listed and self._open(item) != WAITING:
            return None
        o, e = item.options, item.entry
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
        before = {os.path.normcase(n) for n in os.listdir(folder)}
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
        # the second downloader also names the files of a page that were here
        old = [p for p in paths if os.path.normcase(os.path.basename(p)) in before]
        paths = [p for p in paths if p not in old]
        if not paths:
            self._change(item, path=old[-1], method=method, text="Already here")
            return None
        text = self._landed(item, paths)
        path = paths[-1]
        self._change(item, path=path, method=method, text=text,
                     size=os.path.getsize(path) if os.path.isfile(path) else item.size)
        for fn in self._on_saved:
            for p in paths:
                fn(p, dict(e))
        self.app.emit("folder.changed", folder)

    def _landed(self, item, paths):
        """Compare finished files with the whole folder, byte for byte. They all
        stay; Clean up is told which ones are exact copies, and of what.
        Returns what to say."""
        o, text = item.options, "Done"
        c = self._comparers.get(self._place(o))
        if o.is_part or item.entry["state"] not in ("new", "check"):
            c = None                    # chosen although the video is here
        for path in paths:
            other = None
            if c:
                with c.landing:
                    other = c.copy_of(path)
                    c.landed(path, item.key()[0])
            marked = self._mark(path, other)
            if other:
                text = f"Exact copy of “{os.path.basename(other)}”." + (
                    " You can check it in Clean up." if marked else "")
        return text

    def _mark(self, path, same_as=None):
        """Tell Clean up about a finished file. It is only kept in memory, and
        the download is complete without it, whatever goes wrong there. True if
        that worked."""
        try:
            self.app.call("folder.landed", {"path": path, "same_as": same_as})
        except Exception:
            return False
        return True

    def _open(self, item):
        """Find out what a link is. A list puts its videos in the queue; for a
        single video this returns WAITING."""
        o, e = item.options, item.entry
        self._change(item, text="Looking at the link")
        found = self.sites.look(e["url"], item.control, o.sign_in, o.format_args(),
                                say=lambda text: self._change(item, text=text))
        if found["kind"] in ("playlist", "channel"):
            self._expand(item, found)
            return DONE
        return WAITING if self._identify(item, found["entries"][0]) else DONE

    def _identify(self, item, entry):
        """It is clear now which video a link is. False if it is queued already."""
        with self._lock:
            e = item.entry
            item.entry = dict(entry, url=e["url"], state=e["state"])
            item.listed = True
            # a playlist may have brought the same one in the meantime
            twin = any(i is not item and i.state in (WAITING, RUNNING, PAUSED)
                       and i.key() == item.key() for i in self._items)
        self._tell(item)
        if twin:
            self._change(item, text="Already in the queue")
        return not twin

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
        return os.path.normcase(o.folder), o.kind if o.kind == VIDEO else o.preset

    def _to_check(self, item):
        """Does this waiting item still have to be compared? Not if the person
        chose it although it's here, or wants only a part or another quality."""
        if item.state != WAITING or item.checked:
            return False
        o, e = item.options, item.entry
        return not item.listed or not (
            e.get("live") or o.is_part or o.format_id or e["state"] not in ("new", "check"))

    def _comparer(self, o, files=None, control=None):
        """The Comparer for a folder, with the files that are there now."""
        if files is None:
            files = have.local_files(o.folder, control)
        # sound that is converted here has no bytes in common with the site's
        files = [] if o.converts_sound else have.usable(files, o.kind, o.file_types)
        with self._lock:
            c = self._comparers.get(self._place(o))
            if c is None:
                c = self._comparers[self._place(o)] = compare.Comparer([], o.kind)
        c.update(files)
        return c

    def _check_all(self, control):
        """Compare everything that waits, before anything is downloaded. Many
        videos share one run of the downloader, which is far quicker than one
        each."""
        done = dict.fromkeys(("done", "have", "same", "new", "unknown"), 0)
        fresh = {}
        try:
            self._first_tools(control)
            while True:
                with self._lock:
                    todo = sorted((i for i in self._items if self._to_check(i)),
                                  key=lambda i: i.failed_at)
                    if control.cancelled or not (self._running and todo):
                        if not todo:
                            self._clear = self._running = self._running and self._sensible()
                        break
                    # one that failed is asked about by itself, after the others
                    first = next((i for i in todo if self._pause(i) <= 0), todo[0])
                    place, host = self._place(first.options), host_of(first)
                    group = [i for i in todo if self._place(i.options) == place and host_of(i) == host
                             and i.asked == first.asked
                             and i.options.sign_in == first.options.sign_in
                             and i.options.format_args() == first.options.format_args()]
                    sample = self._samples.setdefault((*place, host), Sample())
                    need = PROBE - sample.seen
                    if not sample.judged and len(group) > need > 0:     # spread over the list
                        group = [group[int(n * len(group) / need)] for n in range(need)]
                    batch, pause = group[:BATCH], self._pause(first)
                if pause > 0:
                    control.wait(min(pause, 5))
                    continue
                if place not in fresh:
                    self._progress(done, None, "Reading your folder")
                    fresh[place] = self._comparer(first.options, control=control)
                c = fresh[place]
                c.say = lambda text: self._progress(done, c, text)
                self._progress(done, c)
                self._check_batch(batch, c, sample, control, done)
                self._judge(sample)
        except Cancelled:
            pass
        except Exception as exc:
            with self._lock:
                self._running = False
                self._notice = f"The check before downloading stopped. {error_dict(exc)['message']}"
        with self._lock:
            self._checking = self._check = None
            if self._running and any(self._to_check(i) for i in self._items):
                self._staff()       # started again while this one was stopping
            self._wake.notify_all()
        self.app.emit("downloads.check", None)
        self._tell_queue()

    def _first_tools(self, control):
        for name in tools.missing(["yt-dlp"]):
            self._progress({"done": 0}, None, f"Getting {name}")
            tools.install(name, lambda done, total: control.check())

    def _pause(self, item):
        hold = self._holds.get(host_of(item))
        return hold.until - time.time() if hold else 0

    def _progress(self, done, c, text=None):
        self._told = time.monotonic()
        with self._lock:
            left = sum(self._to_check(i) for i in self._items)
            zero = dict.fromkeys(("done", "have", "same", "new", "unknown"), 0)
            self._check = dict(zero, **done, total=done["done"] + left, how=c.how() if c else None)
            if text:
                self._check["text"] = text
            check = self._check
        self.app.emit("downloads.check", check)

    def _check_batch(self, batch, c, sample, control, done):
        by_id = {}
        for i in batch:
            here = c.named(i.entry) if i.listed else None
            if here:
                self._verdict(i, compare.HAVE, here, c, sample, done)
            else:
                by_id[i.id] = i
        if not by_id:
            return
        o, lists = batch[0].options, []

        def each(iid, info):
            control.check()
            item = by_id.pop(iid, None)
            if item is None:
                return
            if info.get("_type") == "playlist":
                lists.append(item)
            else:
                try:
                    self._check_one(item, [info], entry_from(info), c, sample, done)
                except Failure as exc:      # reading it failed, so it is asked about again
                    by_id[iid], exc.keys = item, [iid]
                    exc.reading = True
                    raise
            self._worked(host_of(item), item)

        why = {}
        try:
            ask = []
            for i in list(by_id.values()):
                if i.entry.get("referer"):      # caught on a page: this is the video itself
                    media = i.entry["url"]
                    each(i.id, {"formats": [{
                        "format_id": "caught", "url": media, "http_headers": {"Referer": i.entry["referer"]},
                        "protocol": "m3u8_native" if ".m3u8" in media else "https"}]})
                else:
                    ask.append((i.id, i.entry))
            # where only the second downloader works, each page is looked at by itself
            if ask and self.sites.works(ask[0][1]["url"]) != SECOND:
                why = self.sites.details(ask, control, each, o.sign_in, o.format_args())
        except Cancelled:
            raise
        except Exception as exc:
            if self._no_answer(list(by_id.values()), exc, c, sample, control, done):
                return      # lists that were found are asked about again as well
            why = dict.fromkeys(by_id, exc)
        for item, reason in [(i, None) for i in lists] + [(i, why.get(iid)) for iid, i in by_id.items()]:
            if self._pause(item) > 0:
                break           # the site wants a break: the rest is asked about after it
            self._look_alone(item, reason, c, sample, control, done)

    def _no_answer(self, items, exc, c, sample, control, done):
        """The connection failed or the site refused. True if that was dealt
        with: the videos are asked about again later, or given up."""
        code = getattr(exc, "code", None)
        if code not in WAIT or not items:
            return False
        about = [i for i in items if i.id in exc.keys] or items
        fine = self._still_works(about[0], c, control)
        with self._lock:
            for i in about:
                i.asked += 1
                i.failed_at = time.time()
            # it is the video, or it's down for good
            given_up = [i for i in about if i.asked >= 2 and fine or code == "network" and i.asked >= 3]
        for i in given_up:
            if exc.reading:
                self._verdict(i, compare.UNKNOWN, exc, c, sample, done)
            else:
                self._fail(i, exc, done)
        if len(given_up) < len(about) and not fine:
            self._rest(about[0], exc)
            self._tell_queue()
        return True

    def _still_works(self, item, c, control):
        """Is it only this video? Ask for one that worked before."""
        hold = self._holds.get(host_of(item))
        good = hold and hold.good
        if not good or good is item:
            return False
        o = good.options
        info = self.sites.again(good.entry, control, o.sign_in, o.format_args())
        return bool(info) and c.readable(info)

    def _look_alone(self, item, why, c, sample, control, done):
        """A link that the quick way had no answer for, or that is a list."""
        control.check()
        if why and why.code in (FINAL | NEEDS_SIGN_IN) - set(WAIT):
            return self._fail(item, why, done)
        if sample.hopeless >= HOPELESS:
            return self._verdict(item, compare.UNKNOWN, why, c, sample, done)
        result = {}

        def work(item):
            e, o = item.entry, item.options
            if e.get("number"):         # one of several on a page: all are read at once
                self.sites.look(e["url"], item.control, o.sign_in, o.format_args())
                known = self.sites.info(address(e))
                if known:
                    result["infos"] = [known[0]]
                return WAITING
            found = self.sites.look(e["url"], item.control, o.sign_in, o.format_args(),
                                    say=lambda text: self._change(item, text=text))
            if found["kind"] in ("playlist", "channel"):
                self._expand(item, found)
                return DONE
            result["infos"] = found.get("files") or [found["info"]]
            result["entry"] = found["entries"][0]
            return WAITING

        with self._lock:
            if item.state != WAITING:
                return None
            item.state, item.intent, item.control = RUNNING, None, Control(lambda: control.cancelled)
        self._tell(item)

        def attempt(item):
            try:
                return work(item)
            except Failure as exc:
                if exc.code in WAIT:        # it goes back to the ones to check
                    result["wait"], item.intent = exc, item.intent or WAITING
                    raise Cancelled() from exc
                if exc.code in FINAL | NEEDS_SIGN_IN | {"incomplete", "unsupported"}:
                    raise
                result["why"] = exc
                return WAITING
        self._run(item, attempt)
        item.control = None
        self._tell(item)
        control.check()
        if item.state != WAITING:       # a list was opened, or it failed
            done["done"] += item.state in (DONE, FAILED)
            if item.state == FAILED:
                sample.seen, sample.unsure = sample.seen + 1, sample.unsure + 1
                sample.hopeless += 1
                sample.reasons[item.text] += 1
        elif "wait" in result:
            self._no_answer([item], result["wait"], c, sample, control, done)
        elif result.get("infos"):
            sample.hopeless = 0
            try:
                self._check_one(item, result["infos"], result.get("entry"), c, sample, done)
                self._worked(host_of(item), item)
            except Failure as exc:
                exc.keys = [item.id]
                exc.reading = True
                if not self._no_answer([item], exc, c, sample, control, done):
                    self._verdict(item, compare.UNKNOWN, exc, c, sample, done)
        else:
            sample.hopeless += 1
            self._verdict(item, compare.UNKNOWN, result.get("why") or why, c, sample, done)
        return None

    def _check_one(self, item, infos, entry, c, sample, done):
        """infos: the video's details, or one for each video of a post."""
        if not item.listed and entry:
            if not self._identify(item, entry):
                item.state, item.checked = DONE, True
                done["done"] += 1
                return self._tell(item)
            here = c.named(item.entry)
            if here:
                return self._verdict(item, compare.HAVE, here, c, sample, done)
        if not self._to_check(item):    # live, or a part: nothing to compare
            done["done"] += 1
            return None
        key, place = item.key()[0], self._place(item.options)
        with self._lock:
            others = any(i is not item and self._place(i.options) == place for i in self._items)
        got = [c.check(key if len(infos) == 1 else (key, n), info, others)
               for n, info in enumerate(infos)]
        states = {state for state, _ in got}
        state = next((s for s in (compare.UNKNOWN, compare.NEW, compare.SAME, compare.HAVE)
                      if s in states))
        detail = got[0][1]
        if len(infos) > 1 and state == compare.SAME:
            state = compare.NEW         # a post that repeats others only in part
        return self._verdict(item, state, detail, c, sample, done)

    def _verdict(self, item, state, detail, c, sample, done):
        """What the check found out about a video. detail: the file it is, the
        video in the queue that is the same, or why it couldn't be compared."""
        key = item.key()[0]
        with self._lock:
            if item.state != WAITING:       # paused or removed in the meantime
                return
            if state == compare.SAME:
                place = self._place(item.options)
                other = next((i for i in self._items if i is not item and i.key()[0] == detail
                              and self._place(i.options) == place and not i.twin
                              and i.state in (WAITING, RUNNING, PAUSED, UNSURE, DONE)), None)
                if other is None or other.state == DONE and not (
                        other.path and os.path.isfile(other.path)):
                    c.replace(key, detail)
                    state = compare.NEW
                elif other.state == DONE:
                    state, detail = compare.HAVE, other.path
                else:
                    item.twin = other.id
                    item.text = same_as(other)
                    if other.state == UNSURE:
                        state = compare.UNKNOWN
            if state == compare.HAVE:
                item.state, item.text, item.path = DONE, "Already here", detail
                item.percent = 100.0
            elif state == compare.NEW:
                item.text = "New"
            elif state == compare.UNKNOWN:
                reason = detail.message if isinstance(detail, Failure) else \
                    "The site doesn't let the app read enough of this video."
                item.state, item.text = UNSURE, f"Couldn't be compared. {reason}"
                sample.reasons[reason] += 1
                for t in self._items:       # what is the same can't be told either
                    if t.twin == item.id and t.state == WAITING:
                        t.state, t.text = UNSURE, item.text
                        self._tell(t)
            item.checked = True
            done["done"] += 1
            done[state] += 1
            sample.seen += 1
            sample.unsure += state == compare.UNKNOWN
            sample.matched += state == compare.HAVE
        self._tell(item)
        if time.monotonic() - self._told > 0.3:
            self._progress(done, c)

    def _fail(self, item, exc, done):
        with self._lock:
            if item.state != WAITING:
                return
            item.error = dict({"action": "retry"}, **error_dict(exc))
            item.state, item.text = FAILED, item.error["message"]
            done["done"] += 1
            self._release(item)
        self._tell(item)

    def _judge(self, sample):
        """After a first sample: can the videos of this site be compared at all?"""
        with self._lock:
            if sample.judged or sample.seen < PROBE:
                return
            sample.judged = True
            if sample.unsure * 2 <= sample.seen:
                return
            self._running = False
            self._notice = (f"{sample.unsure} of the first {sample.seen} videos couldn't be compared with "
                            f"your files, so nothing was downloaded. {sample.reasons.most_common(1)[0][0]} "
                            "Start again to check the rest.")

    def _sensible(self):
        """Everything was checked. Better ask when a long list and a full
        folder have nothing in common."""
        for (folder, kind, host), s in self._samples.items():
            c = self._comparers.get((folder, kind))
            if s.warned or s.matched or s.seen - s.unsure < PROBE or not c or len(c.paths) < PROBE:
                continue
            s.warned = True
            self._notice = (f"None of the {s.seen - s.unsure:,} videos that were compared match one of your "
                            f"{len(c.paths):,} files, so nothing was downloaded yet. If that is "
                            "right, start again to download them.")
            return False
        return True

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
        counts = self.compare(found, o, item.control, now=False)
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

    def compare(self, found, o, control, progress=None, now=True):
        """Fill in state and path of the entries. Returns the counts. The queue
        does the whole check; with now=True a short list is compared at once."""
        entries, files = found["entries"], have.local_files(o.folder, control)
        got, left = have.match(entries, files, o.kind, o.file_types)
        control.check()
        for e, (state, path) in zip(entries, got):
            e["state"], e["path"] = state, path
        todo = [e for e in entries if e["state"] == have.CHECK]
        if todo and o.converts_sound:       # re-encoded here, so no bytes to compare
            for e in todo:
                e["state"] = have.PROBABLY if len(left) >= len(todo) else have.NEW
        elif todo:
            c = self._comparer(o, files)
            for e in todo:
                path = c.known.get(have.key(e))
                if path:
                    e["state"], e["path"] = have.HAVE, path
            todo = [e for e in todo if e["state"] == have.CHECK]
            if now and len(todo) <= AT_ONCE:
                self._compare_now(todo, c, found, o, control, progress)
        counts = {"new": 0, "have": 0, "probably": 0, "check": 0}
        for e in entries:
            counts[e["state"]] += 1
        return counts

    def _compare_now(self, todo, c, found, o, control, progress):
        count = [0]

        def each(n, info):
            e = todo[n]
            if info.get("_type") != "playlist":     # its videos are compared in the queue
                state, e["path"] = c.check(have.key(e), info)
                if state != compare.UNKNOWN:
                    e["state"] = state
            count[0] += 1
            if progress:
                progress(count[0], len(todo))
        try:
            if found.get("info") and len(todo) == 1:
                return each(0, found["info"])
            self.sites.details(list(enumerate(todo)), control, each, o.sign_in, o.format_args())
        except UserError:
            pass            # the site refuses; the queue asks again later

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
