"""Runs ffmpeg for the folder tools, stoppable from a job."""

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from ..core import UserError
from ..core.media import find_tool, kill_tree
from ..util import IS_WINDOWS, SUBPROC_FLAGS

# other programs go first when the processor is busy
LOW_PRIORITY = subprocess.BELOW_NORMAL_PRIORITY_CLASS if IS_WINDOWS else 0


def need_ffmpeg():
    exe = find_tool("ffmpeg")
    if not exe:
        raise UserError("This needs the ffmpeg helper program, which isn't installed yet.",
                        "no_ffmpeg")
    return exe


class Runner:
    """Starts ffmpeg any number of times; cancelling the job ends them all."""

    def __init__(self, job=None):
        self.exe = need_ffmpeg()
        self.job = job
        self._procs = set()
        self._lock = threading.Lock()
        self._stopped = False
        if job:
            job.on_cancel(self.stop)

    def stop(self):
        with self._lock:
            self._stopped = True
            for p in self._procs:
                kill_tree(p)

    def start(self, args, **kw):
        cmd = [self.exe, "-hide_banner", "-nostats", "-v", "error", *args]
        kw.setdefault("stdin", subprocess.DEVNULL)
        with self._lock:
            if self._stopped:
                return None
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=SUBPROC_FLAGS | LOW_PRIORITY, **kw)
            self._procs.add(p)
            return p

    def finish(self, p):
        with self._lock:
            self._procs.discard(p)

    def output(self, args, timeout=60):
        """What ffmpeg wrote to its standard output; b"" if it failed."""
        p = self.start(args)
        if p is None:
            return b""
        try:
            out, _ = p.communicate(timeout=timeout)
            return out if p.returncode == 0 else b""
        except subprocess.TimeoutExpired:
            kill_tree(p)
            p.communicate()
            return b""
        finally:
            self.finish(p)


def spread(job, fn, items, workers, step=None):
    """{item: fn(item)} using several threads. step(done, total) runs here."""
    items, out = list(items), {}
    pool = ThreadPoolExecutor(workers)
    try:
        jobs = {pool.submit(fn, i): i for i in items}
        for f in as_completed(jobs):
            if job:
                job.check()
            out[jobs[f]] = f.result()
            if step:
                step(len(out), len(items))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return out


def reporter(job):
    """say(percent, text): sends progress at most 10 times a second, and stops
    the work if the job was cancelled."""
    last = 0.0

    def say(percent, text):
        nonlocal last
        if job:
            job.check()
            if time.monotonic() - last > 0.1:
                last = time.monotonic()
                job.progress(percent, text)
    return say
