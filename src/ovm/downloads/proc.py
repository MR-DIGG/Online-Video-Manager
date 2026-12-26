"""Run helper programs so that they can always be stopped completely."""

import os
import signal
import subprocess

from ..util import IS_WINDOWS, SUBPROC_FLAGS


def start(cmd, stdin=False, merge=False, cwd=None):
    """Start a program and read its output as text. Its error output is a
    second pipe, or goes with the rest when merge is set."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return subprocess.Popen(
        cmd, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge else subprocess.PIPE,
        stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1, cwd=cwd,
        env=env, creationflags=SUBPROC_FLAGS, start_new_session=not IS_WINDOWS)


def kill_tree(proc):
    """Stop a program and everything it started. yt-dlp.exe does its real work
    in a child process; ending only the parent leaves that one downloading."""
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15,
                           creationflags=SUBPROC_FLAGS)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
        if proc.poll() is None:
            proc.kill()
    except (OSError, subprocess.SubprocessError):
        pass
