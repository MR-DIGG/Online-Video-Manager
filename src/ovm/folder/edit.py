"""Trims, joins, converts and shrinks. Every edit makes a new file next to the
original, under a passing ".part" name until it is finished."""

import os
import subprocess
import threading

from ..core import UserError
from ..core.media import kill_tree
from .change import free_path
from .ff import Runner, reporter
from .files import probe, read_info

# what each format can hold without re-encoding: (video codecs, sound codecs)
FITS = {
    "mp4": ({"h264", "hevc", "av1"}, {"aac", "mp3"}),
    "mov": ({"h264", "hevc"}, {"aac", "mp3"}),
    "webm": ({"vp8", "vp9", "av1"}, {"opus", "vorbis"}),
    "mkv": (None, None),        # anything
}
MUXER = {"mp4": "mp4", "mov": "mov", "webm": "webm", "mkv": "matroska",
         "m4a": "ipod", "mp3": "mp3", "opus": "opus", "wav": "wav", "flac": "flac"}
SOUND = {"m4a": ["-c:a", "aac", "-b:a", "192k"], "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
         "opus": ["-c:a", "libopus", "-b:a", "160k"], "wav": ["-c:a", "pcm_s16le"],
         "flac": ["-c:a", "flac"]}
SOUND_COPY = {"m4a": {"aac"}, "mp3": {"mp3"}, "opus": {"opus"}, "flac": {"flac"}, "wav": set()}


def _streams(path):
    """(main video stream or None, first sound stream or None)."""
    data = probe(path)
    if data is None:
        raise UserError("This needs the ffmpeg helper programs, which aren't installed yet.",
                        "no_ffmpeg")
    video = audio = None
    for s in data.get("streams", []):
        if (s.get("codec_type") == "video" and video is None
                and not s.get("disposition", {}).get("attached_pic")):
            video = s
        elif s.get("codec_type") == "audio" and audio is None:
            audio = s
    if not (video or audio):
        raise UserError(f"“{os.path.basename(path)}” can't be read as a video.", "unreadable", path)
    return video, audio


def _encode_video(fmt, crf=20):
    if fmt == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", str(crf + 11), "-b:v", "0", "-row-mt", "1",
                "-deadline", "good", "-cpu-used", "4", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]


def _encode_audio(fmt):
    return ["-c:a", "libopus", "-b:a", "160k"] if fmt == "webm" else ["-c:a", "aac", "-b:a", "192k"]


def _container(path):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return ext if ext in FITS else "mp4"


def _even(*more):
    """Filter list ending with the even picture size that h264 needs."""
    return ["-vf", ",".join([*more, "crop=trunc(iw/2)*2:trunc(ih/2)*2"])]


class Work:
    """One ffmpeg run after another, with progress over all of them."""

    def __init__(self, job, count):
        self.job, self.count, self.at = job, count, 0
        self.say = reporter(job)
        self.run = Runner(job)
        self.made = []

    def make(self, args, target, fmt, seconds, text, feed=None):
        """Runs ffmpeg and returns the finished file, `target` or a free name like it."""
        part = target + ".part"
        if os.path.exists(part):
            part = free_path(part)
        muxer = MUXER[fmt]
        faststart = ["-movflags", "+faststart"] if fmt in ("mp4", "mov", "m4a") else []
        cmd = ["-y", *args, *faststart, "-progress", "pipe:1", "-f", muxer, part]
        finished = False
        try:
            self._follow(cmd, seconds, text, feed)
            if not os.path.getsize(part):
                raise UserError("The edit gave an empty file, so it was dropped.", "empty")
            target = free_path(target)
            os.rename(part, target)
            finished = True
        finally:
            if not finished and os.path.exists(part):
                os.remove(part)
        self.made.append(target)
        self.at += 1
        return target

    def _follow(self, cmd, seconds, text, feed):
        p = self.run.start(cmd, stdin=subprocess.PIPE if feed else subprocess.DEVNULL)
        if p is None:
            self.job.check()
        errors = []
        reader = threading.Thread(target=lambda: errors.extend(p.stderr.read().splitlines()[-3:]),
                                  daemon=True)
        reader.start()
        try:
            if feed:
                p.stdin.write(feed.encode("utf-8"))
                p.stdin.close()
            for line in p.stdout:
                key, _, value = line.decode("ascii", "replace").strip().partition("=")
                if key == "out_time_us" and value.lstrip("-").isdigit():
                    share = min(1.0, max(0, int(value)) / 1e6 / seconds) if seconds else 0
                    self.say(100 * (self.at + share) / self.count, text)
            p.wait()
        except BaseException:
            kill_tree(p)
            p.wait()
            raise
        finally:
            reader.join()
            self.run.finish(p)
        self.job.check()
        if p.returncode:
            detail = b"\n".join(errors).decode("utf-8", "replace")
            if "No space left" in detail or "not enough space" in detail.lower():
                raise UserError("The drive is full.", "disk_full", detail)
            raise UserError("The edit didn't work on this file.", "ffmpeg_failed", detail)


def _named(path, note, fmt):
    folder, name = os.path.split(path)
    return os.path.join(folder, f"{os.path.splitext(name)[0]}{note}.{fmt}")


# --------------------------------------------------------------------- actions
def trim(work, path, start=0, end=None, exact=True):
    """Keeps start-end (seconds). Exact re-encodes; otherwise the original
    quality is copied, starting at the nearest earlier point that allows it."""
    length = read_info(path).duration
    start = max(0.0, float(start or 0))
    end = float(end) if end is not None else length
    if length:
        end = min(end or length, length)
    if end is None or end - start < 0.05:
        raise UserError("The end has to come after the start.", "bad_range")
    video, audio = _streams(path)
    fmt = _container(path)
    args = ["-ss", f"{start:.3f}", "-i", path, "-t", f"{end - start:.3f}"]
    if not video:
        fmt = os.path.splitext(path)[1].lower().lstrip(".")
        fmt = fmt if fmt in SOUND else "m4a"
        args += ["-map", "0:a:0", *SOUND[fmt]]
    elif exact:
        args += ["-map", "0:v:0", "-map", "0:a:0?", *_even(), *_encode_video(fmt, 18),
                 *_encode_audio(fmt)]
    else:
        if not _can_copy(fmt, video, audio):
            fmt = "mkv"
        args += ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-avoid_negative_ts", "make_zero"]
    return work.make(args, _named(path, " (trimmed)", fmt), fmt, end - start, "Trimming")


def _can_copy(fmt, video, audio):
    vids, auds = FITS[fmt]
    return ((video is None or vids is None or video["codec_name"] in vids)
            and (audio is None or auds is None or audio["codec_name"] in auds))


def _signature(streams):
    """Equal for files whose streams can be glued together as they are."""
    return [tuple(s.get(k) for k in ("codec_name", "profile", "width", "height", "pix_fmt",
                                     "sample_rate", "channels", "time_base", "extradata_hash",
                                     "r_frame_rate", "sample_aspect_ratio")) if s else None
            for s in streams]


def join(work, paths):
    """One after the other. Matching files are glued without quality loss;
    otherwise everything is fitted into the first video's picture size."""
    if len(paths) < 2:
        raise UserError("Pick at least two videos to join.", "too_few")
    streams = [_streams(p) for p in paths]
    kinds = {bool(v) for v, _ in streams}
    if len(kinds) > 1:
        raise UserError("Videos and sound files can't be joined together.", "mixed")
    lengths = [read_info(p).duration for p in paths]
    if not all(lengths):
        raise UserError("One of the files has no known length, so it can't be joined.", "unreadable")
    total = sum(lengths)
    video, _ = streams[0]
    fmt = _container(paths[0]) if video else "m4a"
    target = _named(paths[0], " (joined)", fmt)
    turned = any("side_data_list" in v for v, _ in streams if v)
    signatures = [_signature(s) for s in streams]
    if (video and not turned and all(s == signatures[0] for s in signatures)
            and _can_copy(fmt, *streams[0])):
        lines = "".join("file 'file:{}'\n".format(p.replace("\\", "/").replace("'", "'\\''"))
                        for p in paths)
        args = ["-f", "concat", "-safe", "0", "-protocol_whitelist", "file,pipe", "-i", "pipe:0",
                "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy"]
        return work.make(args, target, fmt, total, "Joining", feed=lines)

    args, graph, labels = [], "", ""
    for p in paths:
        args += ["-i", p]
    if video:
        first = read_info(paths[0])
        w, h = (first.width or 1280) // 2 * 2, (first.height or 720) // 2 * 2
        num, _, den = (video.get("avg_frame_rate") or "30/1").partition("/")
        rate = float(num) / float(den or 1) if float(den or 1) and float(num) else 30.0
        rate = min(60.0, max(10.0, rate))
    for i, (_, audio) in enumerate(streams):
        if video:
            graph += (f"[{i}:v:0]scale={w}:{h}:force_original_aspect_ratio=decrease,"
                      f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={rate:.3f},"
                      f"format=yuv420p,setpts=PTS-STARTPTS[v{i}];")
            labels += f"[v{i}]"
        if audio:
            graph += (f"[{i}:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:"
                      f"channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}];")
        else:
            graph += f"anullsrc=r=48000:cl=stereo,atrim=0:{lengths[i]:.3f}[a{i}];"
        labels += f"[a{i}]"
    graph += f"{labels}concat=n={len(paths)}:v={int(bool(video))}:a=1" + ("[v][a]" if video else "[a]")
    args += ["-filter_complex", graph, *(["-map", "[v]"] if video else []), "-map", "[a]",
             *(_encode_video(fmt) if video else []), *_encode_audio(fmt)]
    return work.make(args, target, fmt, total, "Joining")


def convert(work, path, format="mp4"):
    """Another file type. What already fits is copied without quality loss."""
    fmt = str(format).lower().lstrip(".")
    if fmt in SOUND:
        return extract_audio(work, path, fmt)
    if fmt not in FITS:
        raise UserError("The app can't make that file type.", "bad_format", fmt)
    video, audio = _streams(path)
    if not video:
        raise UserError("A sound file can't be turned into a video.", "no_video", path)
    vids, auds = FITS[fmt]
    args = ["-i", path, "-map", "0:v:0", "-map", "0:a:0?"]
    if vids is None or video["codec_name"] in vids:
        args += ["-c:v", "copy"]
        if video["codec_name"] == "hevc" and fmt in ("mp4", "mov"):
            args += ["-tag:v", "hvc1"]
    else:
        args += _even() + _encode_video(fmt)
    if audio:
        args += (["-c:a", "copy"] if auds is None or audio["codec_name"] in auds
                 else _encode_audio(fmt))
    return work.make(args, _named(path, "", fmt), fmt, read_info(path).duration, "Converting")


def shrink(work, path, height=720):
    """A smaller mp4: at most `height` lines on the short side, and stronger
    compression."""
    video, _ = _streams(path)
    if not video:
        raise UserError("Only videos can be shrunk.", "no_video", path)
    height = max(144, int(height or 720))
    fit = (f"scale=w='if(gt(iw,ih),-2,min(iw,{height}))':h='if(gt(iw,ih),min(ih,{height}),-2)'")
    args = ["-i", path, "-map", "0:v:0", "-map", "0:a:0?", *_even(fit), *_encode_video("mp4", 26),
            "-c:a", "aac", "-b:a", "128k"]
    made = work.make(args, _named(path, f" ({height}p)", "mp4"), "mp4",
                     read_info(path).duration, "Shrinking")
    if os.path.getsize(made) >= os.path.getsize(path):
        os.remove(made)                 # the file this function just made
        work.made.remove(made)
        raise UserError(f"“{os.path.basename(path)}” is already as small as it gets at this "
                        "size, so no new file was made.", "not_smaller")
    return made


def extract_audio(work, path, format="mp3"):
    fmt = str(format).lower().lstrip(".")
    if fmt not in SOUND:
        raise UserError("The app can't make that file type.", "bad_format", fmt)
    _, audio = _streams(path)
    if not audio:
        raise UserError(f"“{os.path.basename(path)}” has no sound.", "no_sound", path)
    codec = ["-c:a", "copy"] if audio["codec_name"] in SOUND_COPY[fmt] else SOUND[fmt]
    return work.make(["-i", path, "-map", "0:a:0", *codec], _named(path, "", fmt), fmt,
                     read_info(path).duration, "Saving the sound")


ACTIONS = {"trim": trim, "convert": convert, "shrink": shrink, "extract_audio": extract_audio}


def edit(job, action, paths, options):
    """{"paths": new files, "failed": [{path, message}]}."""
    paths = [os.path.abspath(p) for p in paths]
    for p in paths:
        if not os.path.isfile(p):
            raise UserError("That file isn't there any more.", "no_file", p)
    if action == "join":
        work = Work(job, 1)
        join(work, paths, **options)
        return {"paths": work.made, "failed": []}
    if action not in ACTIONS:
        raise UserError("The app doesn't know that edit.", "bad_action", str(action))
    work, failed = Work(job, len(paths) or 1), []
    for i, p in enumerate(paths):
        work.at = i
        try:
            ACTIONS[action](work, p, **options)
        except UserError as exc:
            if len(paths) == 1:
                raise
            failed.append({"path": p, "message": exc.message})
    return {"paths": work.made, "failed": failed}
