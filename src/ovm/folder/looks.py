"""Small fingerprints of what a video shows and how it sounds.

Frames are taken at fixed times from the start, never at a fraction of the
length, so two copies can be compared even if one ends earlier. Decoding is
done by the processor alone; the graphics card isn't used.
"""

import array
import math

# ------------------------------------------------------------------- pictures
SIDE = 32
MIN_CONTRAST = 6.0      # flatter frames (black, plain color) say nothing
# Measured on real footage: other videos score below 0.5 on ALIKE. A fixed
# camera scores up to 1.0 against itself at another moment, so what changes
# between the frames must match too: copies score 0.92 or more on SAME_CHANGE,
# another moment of the same scene below 0.82, even if only a second away.
ALIKE = 0.8
SAME_CHANGE = 0.86
SAME_CHANGE_ALL = 0.75  # the same with the first seconds, where cuts are quick
STILL = 0.004           # less change than this between frames: a still picture
GLANCE_ALIKE = 0.75     # the same for a single frame, which may be slightly late
GLANCE_FAR = 72         # of 256 bits; other videos differ in about 128

# When to look, in seconds from the start.
FIRST = 20.0
SECOND = 8.0
MORE = (1.0, 2.5, 4.0, 8.0, 13.0, 20.0, 32.0, 50.0, 80.0, 130.0)
LATE = (210.0, 340.0, 550.0, 890.0, 1440.0, 2330.0, 3770.0)


def first_times(seconds):
    """Where to look at every video. Short ones need more places, so that they
    share one with a copy that ends a little earlier."""
    if seconds is None or seconds >= FIRST + 4:
        return (FIRST,)
    return (4.0, FIRST) if seconds >= 8 else (1.0, 2.5, 4.0)


class Frame:
    """One tiny gray picture with a 256-bit summary for quick comparing."""
    __slots__ = ("raw", "bits", "_unit")

    def __init__(self, raw):
        self.raw = raw
        self._unit = None
        small = [raw[i] + raw[i + 1] + raw[i + SIDE] + raw[i + SIDE + 1]
                 for y in range(0, SIDE, 2) for i in range(y * SIDE, (y + 1) * SIDE, 2)]
        mean = sum(small) / len(small)
        self.bits = int("".join("1" if v > mean else "0" for v in small), 2)
    @property
    def contrast(self):
        mean = sum(self.raw) / len(self.raw)
        return math.sqrt(math.sumprod(self.raw, self.raw) / len(self.raw) - mean * mean)

    @property
    def unit(self):
        """The pixels with brightness and contrast taken out."""
        if self._unit is None:
            mean = sum(self.raw) / len(self.raw)
            power = self.contrast * math.sqrt(len(self.raw))
            self._unit = array.array("f", ((v - mean) / power for v in self.raw))
        return self._unit


def glance_alike(a, b):
    """Quick first check of one moment of two videos, each a Frame or None."""
    if a and b:
        return ((a.bits ^ b.bits).bit_count() <= GLANCE_FAR
                and math.sumprod(a.unit, b.unit) >= GLANCE_ALIKE)
    # plain in one and clearly not in the other: different
    return not any(f and f.contrast > 2 * MIN_CONTRAST for f in (a, b))


def make_frame(raw):
    """Frame, or None if the picture is flat."""
    frame = Frame(raw)
    return frame if frame.contrast >= MIN_CONTRAST else None


def read_frames(run, path, times):
    """A Frame or None for each time, from a single ffmpeg run if possible."""
    size = SIDE * SIDE

    def grab(ts):
        args, graph = [], ""
        for i, t in enumerate(ts):
            # one thread each: several videos are read side by side instead
            args += ["-threads", "1", "-skip_loop_filter", "all", "-ss", f"{t:.3f}", "-i", path]
            graph += (f"[{i}:v:0]trim=end_frame=1,scale={SIDE}:{SIDE}:flags=area,"
                      f"format=gray,setpts=0,setsar=1[f{i}];")
        graph += "".join(f"[f{i}]" for i in range(len(ts)))
        graph += f"vstack={len(ts)}" if len(ts) > 1 else "null"
        out = run.output([*args, "-filter_complex", graph, "-fps_mode", "passthrough",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        if len(out) != size * len(ts):
            return None
        return [make_frame(out[i * size:(i + 1) * size]) for i in range(len(ts))]

    frames = grab(times)
    if frames is None and len(times) > 1:       # one bad spot spoils the stack
        frames = [(grab([t]) or [None])[0] for t in times]
    return frames or [None] * len(times)


def _same_change(pairs):
    """How alike the changes between frames are (1 is identical), or None if
    neither video changes."""
    def changes(frames):
        mean = [sum(px) / len(frames) for px in zip(*frames)]
        return [v - m for f in frames for v, m in zip(f, mean)]

    da, db = changes([x for x, _ in pairs]), changes([y for _, y in pairs])
    ea, eb = math.sumprod(da, da), math.sumprod(db, db)
    if max(ea, eb) / len(pairs) < STILL:
        return None
    return math.sumprod(da, db) / math.sqrt(ea * eb or 1)


def compare_frames(a, b):
    """Two {time: Frame or None}. "different", "moving" (same footage),
    "still" (same picture throughout) or "unknown" (too few pictures)."""
    times = sorted(a.keys() & b.keys())
    pairs = [(t, (a[t].unit, b[t].unit)) for t in times if a[t] and b[t]]
    if len(pairs) < 3:
        return "unknown"
    if sum(math.sumprod(*p) for _, p in pairs) / len(pairs) < ALIKE:
        return "different"
    everything = _same_change([p for _, p in pairs])
    if everything is not None and everything < SAME_CHANGE_ALL:
        return "different"
    # Many videos of one maker share an opening, so that alone isn't enough.
    late = [p for t, p in pairs if t >= SECOND]
    if len(late) < 3:
        if times[-1] > SECOND:
            return "unknown"
        late = [p for _, p in pairs]
    change = _same_change(late)
    if change is None:
        return "still"
    return "moving" if change >= SAME_CHANGE else "different"


class Summary:
    """All frames of one video as a few big numbers, so that thousands of
    videos of one scene can be compared with each other quickly."""
    __slots__ = ("bits", "mask", "up", "moved", "times", "change")
    STEP = 0.008        # a pixel that changes less than this counts as still

    def __init__(self, frames):
        bits = mask = up = moved = 0
        full = (1 << 256) - 1
        before = None
        for t in MORE:
            f = frames.get(t)
            bits, mask = bits << 256, mask << 256
            up, moved = up << 256, moved << 256
            if f:
                bits, mask = bits | f.bits, mask | full
                if before:
                    d = [y - x for x, y in zip(before.unit[::4], f.unit[::4])]
                    up |= int("".join("1" if v > 0 else "0" for v in d), 2)
                    moved |= int("".join("1" if abs(v) > self.STEP else "0" for v in d), 2)
            before = f
        self.bits, self.mask, self.up, self.moved = bits, mask, up, moved
        # what differs from the video's average picture, scaled to length 1
        self.times = tuple(t for t in MORE if frames.get(t))
        some = [frames[t].unit[::4] for t in self.times]
        mean = [sum(px) / len(some) for px in zip(*some)]
        d = array.array("f", (v - m for f in some for v, m in zip(f, mean)))
        power = math.sqrt(math.sumprod(d, d))
        self.change = None
        if len(some) >= 3 and power * power * 4 / len(some) >= STILL:
            self.change = array.array("f", (v / power for v in d))

    def close(self, other):
        both = self.mask & other.mask
        n = both.bit_count()
        if not n or ((self.bits ^ other.bits) & both).bit_count() * 256 > GLANCE_FAR * n:
            return False
        both = self.moved & other.moved
        n = both.bit_count()
        if n >= 40 and ((self.up ^ other.up) & both).bit_count() > 0.35 * n:
            return False
        if self.change and other.change and self.times == other.times:
            return math.sumprod(self.change, other.change) > 0.4
        return True


# ---------------------------------------------------------------------- sound
SOUND_RATE = 4000
SOUND_STEP = 40                 # 10 ms at that rate
SOUND_BLUR = 5                  # steps averaged, so exact timing matters less
SOUND_SLACK = 30                # steps two copies may be out of line
SAME_SOUND = 0.9


def read_loudness(run, path, start, seconds=10):
    """How loud a stretch of sound is, every 10 ms."""
    raw = run.output(["-ss", f"{start:.3f}", "-t", str(seconds), "-i", path,
                      "-map", "0:a:0", "-ac", "1", "-ar", str(SOUND_RATE),
                      "-f", "s16le", "-"])
    pcm = array.array("h", raw[:len(raw) // 2 * 2])
    loud = [math.sqrt(math.sumprod(w, w) / SOUND_STEP)
            for w in (pcm[i:i + SOUND_STEP] for i in range(0, len(pcm) - SOUND_STEP + 1, SOUND_STEP))]
    return [sum(loud[i:i + SOUND_BLUR]) / SOUND_BLUR for i in range(len(loud) - SOUND_BLUR + 1)]


def same_sound(a, b):
    """True, False, or None when the sound says nothing (silence, a hum)."""
    slack = SOUND_SLACK
    n = min(len(a), len(b)) - 2 * slack
    if n < 100:
        return None

    def shape(x):
        m = sum(x) / len(x)
        d = [v - m for v in x]
        p = math.sqrt(math.sumprod(d, d))
        steady = p / math.sqrt(len(x)) < max(20.0, 0.05 * m)
        return None if steady else [v / p for v in d]

    mid = shape(a[slack:slack + n])
    if mid is None or shape(b[slack:slack + n]) is None:
        return None
    best = 0.0
    for shift in range(2 * slack + 1):
        other = shape(b[shift:shift + n])
        if other:
            best = max(best, math.sumprod(mid, other))
    return best >= SAME_SOUND


SONG_SECONDS = 40


class Song:
    """Rises and falls in loudness over the first 40 seconds of a sound file,
    one bit per tenth of a second."""
    __slots__ = ("loud", "up", "clear", "n")

    def __init__(self, loud):
        self.loud = loud
        tenths = [sum(loud[i:i + 10]) / 10 for i in range(0, len(loud) - 9, 10)]
        self.up = self.clear = 0
        self.n = len(tenths)
        for i, v in enumerate(tenths):      # bit i = tenth i, whatever the length
            near = tenths[max(0, i - 10):i + 11]
            mean = sum(near) / len(near)
            self.up |= (v > mean) << i
            self.clear |= (abs(v - mean) > max(20.0, 0.05 * mean)) << i

    def close(self, other):
        both = self.clear & other.clear
        n = both.bit_count()
        return n >= 30 and ((self.up ^ other.up) & both).bit_count() < 0.25 * n
