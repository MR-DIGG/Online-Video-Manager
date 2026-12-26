"""Makes a playable copy of a video the web view can't decode. Only when asked;
the original is never touched."""

import os
import re
import subprocess

from ..core import UserError
from ..core.media import find_tool, probe
from ..util import SUBPROC_FLAGS


def free_path(path):
    """path, or path with a number if that name is taken."""
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = f"{stem} {n}{ext}"
        n += 1
    return path


def _codecs(src):
    """What to do with picture and sound, and the length in seconds (or 0).
    Often only the wrapper is the problem: then copying is quick and lossless."""
    info = probe(src) or {}
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    if video.get("codec_name") == "h264" and video.get("pix_fmt") in ("yuv420p", "yuvj420p"):
        v = ["-c:v", "copy"]
    else:
        v = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
    a = ["-c:a", "copy"] if audio.get("codec_name") == "aac" else ["-c:a", "aac", "-b:a", "192k"]
    try:
        total = float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        total = 0
    return v, a, total


def playable_copy(src, job):
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise UserError("Converting needs ffmpeg, which isn't installed.", "no_ffmpeg")
    video, audio, total = _codecs(src)
    target = free_path(os.path.splitext(src)[0] + " (playable).mp4")
    part = target + ".part"
    try:
        for attempt in (video, None):
            if attempt is None:             # copying failed: convert properly
                attempt = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
                audio = ["-c:a", "aac", "-b:a", "192k"]
            cmd = [ffmpeg, "-v", "error", "-nostdin", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
                   *attempt, *audio, "-movflags", "+faststart", "-progress", "pipe:1", "-f", "mp4", part]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", creationflags=SUBPROC_FLAGS)
            job.on_cancel(proc.kill)
            said = []
            for line in proc.stdout:
                m = re.match(r"out_time_us=(\d+)", line)
                if m and not job.cancelled:
                    job.progress(min(99, int(m.group(1)) / 1e4 / total) if total else None, "Converting")
                elif not re.match(r"\w+=", line) and line.strip():
                    said.append(line.strip())
            proc.wait()
            job.check()
            if proc.returncode == 0:
                os.replace(part, target)
                return target
            if "copy" not in attempt:
                break
        raise UserError("This video couldn't be converted. The file may be damaged.",
                        "convert_failed", "\n".join(said[-3:]))
    finally:
        if os.path.exists(part):            # our own unfinished copy, never the original
            os.remove(part)
