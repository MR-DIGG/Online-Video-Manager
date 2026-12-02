"""Small helpers: paths, sizes, opening files, persistent settings."""

import json
import os
import subprocess
import sys

from . import APP_ID

IS_WINDOWS = sys.platform.startswith("win")
FROZEN = getattr(sys, "frozen", False)
SUBPROC_FLAGS = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0


def resource_path(*parts):
    """Path to a bundled file (works from source and from the built exe)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, *parts)
    here = os.path.dirname(os.path.abspath(__file__))          # src/ovm
    if parts and parts[0] == "assets":
        return os.path.join(os.path.dirname(os.path.dirname(here)), *parts)
    return os.path.join(here, *parts)


def data_dir():
    """Per-user folder for settings, cache and helper tools."""
    if IS_WINDOWS:
        root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        root = os.environ.get("XDG_DATA_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "share")
    d = os.path.join(root, APP_ID)
    os.makedirs(d, exist_ok=True)
    return d


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024


def open_path(path):
    if IS_WINDOWS:
        os.startfile(path)  # noqa: S606 (Windows only)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def self_command(*args):
    """Command line that re-launches this app with extra arguments."""
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, "-m", "ovm", *args]


class Settings:
    """Tiny JSON settings store that never raises."""

    def __init__(self, path=None):
        self.path = path or os.path.join(data_dir(), "settings.json")
        self.data = {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data = loaded
        except Exception:
            pass

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            pass
