"""Background jobs with progress, cancel and errors, reported as events."""

import itertools
import threading
import traceback


class UserError(Exception):
    """A failure to show as is. `code` is for the interface, `message` is one
    plain sentence, `detail` is optional technical text."""

    def __init__(self, message, code="failed", detail=""):
        super().__init__(message)
        self.message, self.code, self.detail = message, code, detail

    def to_dict(self):
        return {"code": self.code, "message": self.message, "detail": self.detail}


class Cancelled(Exception):
    """Raised inside a job when the user cancelled it."""


def error_dict(exc):
    if isinstance(exc, UserError):
        return exc.to_dict()
    return {"code": "internal", "message": "Something went wrong in the app.",
            "detail": "".join(traceback.format_exception_only(type(exc), exc)).strip()}


class Job:
    def __init__(self, manager, jid, kind, title):
        self._manager = manager
        self.id, self.kind, self.title = jid, kind, title
        self.state = "running"          # running | done | failed | cancelled
        self.percent = None             # 0-100, or None when unknown
        self.text = ""
        self.result = None
        self.error = None
        self._cancel = threading.Event()
        self._finished = threading.Event()
        self._on_cancel = []
        self._lock = threading.Lock()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def check(self):
        """Call between steps: stops the job if the user cancelled it."""
        if self.cancelled:
            raise Cancelled()

    def on_cancel(self, fn):
        """Run fn() when cancelled, e.g. to kill a subprocess."""
        with self._lock:
            if not self.cancelled:
                self._on_cancel.append(fn)
                return
        fn()

    def progress(self, percent=None, text=None):
        self.check()
        self.percent = None if percent is None else max(0.0, min(100.0, float(percent)))
        if text is not None:
            self.text = text
        self._manager.publish(self)

    def cancel(self):
        with self._lock:
            if self.state != "running" or self.cancelled:
                return
            self._cancel.set()
            callbacks, self._on_cancel = self._on_cancel, []
        for fn in callbacks:
            try:
                fn()
            except Exception:
                pass

    def wait(self, timeout=None):
        return self._finished.wait(timeout)

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "title": self.title,
                "state": self.state, "percent": self.percent, "text": self.text,
                "result": self.result, "error": self.error}


class JobManager:
    KEEP = 50       # finished jobs kept in memory so the page can still ask

    def __init__(self, emit):
        self._emit = emit
        self._ids = itertools.count(1)
        self._jobs = {}
        self._lock = threading.Lock()

    def start(self, kind, title, fn):
        """Run fn(job) on its own thread. Its return value (plain JSON data)
        becomes job.result."""
        with self._lock:
            job = Job(self, f"j{next(self._ids)}", kind, title)
            self._jobs[job.id] = job
            done = [j for j in self._jobs.values() if j.state != "running"]
            for old in done[:-self.KEEP]:
                del self._jobs[old.id]
        self.publish(job)
        threading.Thread(target=self._run, args=(job, fn), daemon=True).start()
        return job

    def _run(self, job, fn):
        try:
            result = fn(job)
            state, error = ("cancelled", None) if job.cancelled else ("done", None)
        except Cancelled:
            result, state, error = None, "cancelled", None
        except Exception as exc:
            result, error = None, error_dict(exc)
            state = "cancelled" if job.cancelled else "failed"
            if state == "cancelled":
                error = None
        with job._lock:
            job.result, job.error, job.state = result, error, state
            if state == "done":
                job.percent = 100.0
        self.publish(job)
        job._finished.set()

    def publish(self, job):
        self._emit("job", job.to_dict())

    def get(self, jid):
        with self._lock:
            job = self._jobs.get(jid)
        if job is None:
            raise UserError("That task is no longer running.", "no_such_job")
        return job

    def list(self):
        with self._lock:
            return [j.to_dict() for j in self._jobs.values()]

    def cancel_all(self):
        with self._lock:
            jobs = list(self._jobs.values())
        for j in jobs:
            j.cancel()
