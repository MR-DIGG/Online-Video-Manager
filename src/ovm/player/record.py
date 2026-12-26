"""Writes a recording of the wall to the file the user chose."""

import os
import subprocess
import threading

from ..core.media import find_tool
from ..util import SUBPROC_FLAGS
from .convert import free_path


class Recording:
    def __init__(self, target, ext):
        if os.path.splitext(target)[1].lower() != "." + ext:
            target = free_path(target + "." + ext)
        self.target, self.ext = target, ext
        self._part = free_path(target + ".part")
        self._file = open(self._part, "wb")
        self._lock = threading.Lock()

    def write(self, data):
        with self._lock:
            if self._file:
                self._file.write(data)

    def finish(self):
        """Returns the finished file's path, or None if nothing was recorded."""
        with self._lock:
            if self._file is None:
                return None
            self._file.close()
            self._file = None
        if not os.path.getsize(self._part):
            os.remove(self._part)
            return None
        # It arrives as a live stream. Repacking it (no re-encoding) adds the
        # length, so other players can skip around in it.
        ffmpeg = find_tool("ffmpeg")
        if ffmpeg:
            tidy = free_path(self.target + ".tidy")
            done = subprocess.run(
                [ffmpeg, "-v", "error", "-nostdin", "-y", "-i", self._part, "-c", "copy",
                 *(["-movflags", "+faststart"] if self.ext == "mp4" else []), "-f", self.ext, tidy],
                capture_output=True, creationflags=SUBPROC_FLAGS)
            if done.returncode == 0:
                os.replace(tidy, self.target)
                os.remove(self._part)
                return self.target
            if os.path.exists(tidy):
                os.remove(tidy)
        os.replace(self._part, self.target)
        return self.target
