"""Use the built exe like a person would, on Windows, with real videos:

    python tests/windows_check.py dist/OnlineVideoManager.exe OUT_FOLDER

It clicks through the app's own windows over the web view's debugging port and
leaves pictures of them in OUT_FOLDER. The build runs it on every change.
"""

import json
import os
import shutil
import subprocess
import sys
import time

import psutil
from PIL import ImageGrab
from playwright.sync_api import sync_playwright

PORT = 9333
PLAYING = """() => [...document.querySelectorAll('video')]
    .filter(v => v.offsetWidth && !v.paused && v.currentTime > 0 && v.readyState > 2).length"""
failed = []


def check(name, ok, note=""):
    print("ok  " if ok else "FAIL", name, note, flush=True)
    if not ok:
        failed.append(name)


def wait(test, seconds=20, pause=time.sleep):
    end = time.time() + seconds
    while time.time() < end:
        got = test()
        if got:
            return got
        pause(0.2)
    return test()


def make_videos(folder):
    os.makedirs(folder)
    for i in range(12):
        subprocess.run(["ffmpeg", "-v", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=s=1280x720:r=30:d={12 + i}",
                        "-f", "lavfi", "-i", f"sine=f={250 + 40 * i}:d={12 + i}",
                        "-vf", f"hue=h={i * 30}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-movflags", "+faststart",
                        os.path.join(folder, f"Clip {i + 1:02}.mp4")], check=True)
    shutil.copy(os.path.join(folder, "Clip 03.mp4"), os.path.join(folder, "Copy of three.mp4"))


def use(p, folder, data, out, pid):
    browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
    context = browser.contexts[0]

    def opened():                       # right after connecting, it can still say about:blank
        return next((x for x in context.pages if "/ui/" in x.url), None)

    def news(seconds):
        if context.pages:
            context.pages[0].wait_for_timeout(seconds * 1000)
        else:
            context.wait_for_event("page", timeout=20000)

    page = globals()["wait"](opened, pause=news)
    if not page:
        sys.exit(f"the main page never showed up: {[x.url for x in context.pages]}")
    page.set_default_timeout(20000)

    def wait(test, seconds=20):         # news about windows only arrives this way
        return globals()["wait"](test, seconds, lambda s: page.wait_for_timeout(s * 1000))

    page.wait_for_selector("body[data-ready]")
    shot = lambda name, on=page: on.screenshot(path=os.path.join(out, name + ".png"))  # noqa: E731
    call = lambda name, args={}: page.evaluate(                                         # noqa: E731
        "([n, a]) => OVM.call(n, a)", [name, args])

    check("old scan cache is gone", bool(wait(
        lambda: not os.path.exists(os.path.join(data, "scan_cache.json")))))

    def settings():
        page.click("nav >> text=Settings")
        page.click("#settings >> text=Update tools")
        page.wait_for_selector(".toast", timeout=180000)
        check("helper programs install", all(t["version"] for t in call("downloads.tools")),
              page.locator(".toast").first.inner_text())
        shot("settings")
        page.locator(".toast .x").first.click()

    def files():
        page.click("nav >> text=Folder")
        page.wait_for_selector(".f")
        check("pictures of the files", wait(lambda: page.evaluate(
            "() => { const i = [...document.querySelectorAll('.f img')];"
            " return i.length > 9 && i.slice(0, 6).every(x => x.naturalWidth) }")))
        shot("folder")
        page.locator(".f", has_text="Clip 01").click()
        page.click("#folder .foot >> text=Rename")
        page.wait_for_selector("dialog td")
        page.click("dialog .go")
        check("rename", bool(wait(lambda: not os.path.exists(os.path.join(folder, "Clip 01.mp4")))))
        page.click("text=Undo rename")
        check("undo rename", bool(wait(lambda: os.path.exists(os.path.join(folder, "Clip 01.mp4")))))

    def copies():
        page.click("nav >> text=Clean up")
        page.click("#cleanup .foot .go")
        page.wait_for_selector(".pair", timeout=60000)
        check("only the real copy is found", page.locator(".pair").count() == 1)
        shot("cleanup")
        page.click("#cleanup .foot .bad")
        n = wait(lambda: page.evaluate(PLAYING) == 2)
        check("the marked file plays next to the one that stays", bool(n), f"{page.evaluate(PLAYING)} playing")
        shot("cleanup-marked")
        page.click("#cleanup .foot .bad")       # while both are playing
        page.click("dialog .bad")
        left = lambda: [n for n in os.listdir(folder) if n in ("Clip 03.mp4", "Copy of three.mp4")]  # noqa: E731
        check("the copy goes to the Recycle Bin", bool(wait(lambda: len(left()) == 1)), str(left()))
        landed = os.path.join(folder, "Just downloaded.mp4")
        shutil.copy(os.path.join(folder, "Clip 05.mp4"), landed)
        call("folder.landed", {"path": landed, "same_as": os.path.join(folder, "Clip 05.mp4")})
        check("a downloaded copy is listed without a search", bool(wait(
            lambda: page.locator(".group", has_text="Just downloaded").count() == 1)))
        page.select_option("#cleanup select", "landed")
        page.click("#cleanup .foot .go")
        check("only what just landed is checked", bool(wait(
            lambda: page.locator(".group", has_text="Just landed").count() == 1)))
        page.click("#cleanup .foot .bad")
        wait(lambda: page.evaluate(PLAYING) == 2)
        page.click("#cleanup .foot .bad")
        page.click("dialog .bad")
        check("the downloaded copy goes, the older file stays", bool(wait(lambda: not os.path.exists(landed)))
              and os.path.exists(os.path.join(folder, "Clip 05.mp4")))

    def walls():
        page.click("nav >> text=Multiplay")
        wall = wait(lambda: next((f for f in page.frames if "/multiplay/" in f.url), None))
        wall.wait_for_selector("#start")
        n = wait(lambda: wall.evaluate(PLAYING) > 2 and wall.evaluate(PLAYING))
        check("collage plays", bool(n), f"{n} playing")
        shot("multiplay")
        wall.click("#panel >> text=Grid")
        n = wait(lambda: wall.evaluate(PLAYING) >= 4 and wall.evaluate(PLAYING))
        page.wait_for_timeout(3000)
        check("grid plays", wall.evaluate(PLAYING) >= 4, f"{wall.evaluate(PLAYING)} playing")
        shot("multiplay-grid")
        began = time.time()
        call("shell.info")
        check("the app answers while videos play", time.time() - began < 2, f"{time.time() - began:.2f} s")
        print("     recording formats:", wall.evaluate(
            "() => ['video/mp4;codecs=avc1.640028,mp4a.40.2', 'video/webm;codecs=vp9,opus']"
            ".filter(t => MediaRecorder.isTypeSupported(t))"), flush=True)

        full = "() => innerWidth === screen.width && innerHeight === screen.height"
        before = page.evaluate("() => [innerWidth, innerHeight]")
        wall.click("#full")
        check("fullscreen fills the screen", bool(wait(lambda: page.evaluate(full), 6)),
              str(page.evaluate("() => [innerWidth, innerHeight, screen.width, screen.height]")))
        check("the menu is hidden", not page.locator("nav").is_visible())
        shot("fullscreen")
        wall.press("body", "Escape")
        check("escape goes back", bool(wait(lambda: page.locator("nav").is_visible()
              and page.evaluate("() => [innerWidth, innerHeight]") == before, 6)),
              str(page.evaluate("() => [innerWidth, innerHeight]")))

        wall.click("#screens")
        wall.click("#menu >> text=Open a wall on screen 1")
        extra = wait(lambda: next((x for x in browser.contexts[0].pages if "hand=" in x.url), None))
        check("another wall opens", bool(extra))
        if extra:
            n = wait(lambda: extra.evaluate(PLAYING) > 1 and extra.evaluate(PLAYING))
            check("the other wall plays", bool(n), f"{n} playing")
            try:
                extra.keyboard.press("Escape")
            except Exception:           # it closed before the key came up again
                pass
            check("escape closes it", bool(wait(lambda: extra.is_closed(), 8)))

    def downloading():
        page.click("nav >> text=Download")
        wall = next(f for f in page.frames if "/multiplay/" in f.url)
        check("a hidden wall stops playing", bool(wait(lambda: wall.evaluate(PLAYING) == 0, 5)))
        page.fill("#download textarea", "http://127.0.0.1:9/nothing.mp4")
        page.keyboard.press("Enter")
        page.wait_for_selector("#download .card .red, .toast", timeout=90000)
        said = page.locator("#download .card .red, .toast").first.inner_text()
        if page.locator("#download summary").count():
            said += " | " + page.locator("#download details pre").first.text_content()
        check("a dead link is explained", "The connection failed" in said, said)
        shot("download")

    def thousands():
        """A folder of 5,000 videos and a playlist of 6,000, 1,000 to get."""
        many = os.path.join(os.path.dirname(folder), "many videos")
        os.makedirs(many)
        for i in range(5000):
            os.link(os.path.join(folder, f"Clip {i % 5 + 4:02}.mp4"), os.path.join(many, f"Video {i + 1:04}.mp4"))
        page.evaluate("""() => { window.freezes = [];
            new PerformanceObserver(l => l.getEntries().forEach(e => freezes.push(Math.round(e.duration))))
                .observe({entryTypes: ['longtask']}) }""")
        worst = lambda: page.evaluate("() => Math.max(0, ...freezes.splice(0))")        # noqa: E731
        call("shell.set", {"values": {"workdir": many}})
        began = time.time()
        page.click("nav >> text=Folder")
        ready = wait(lambda: page.locator(".f").count() == 5000, 60)
        check("a folder of 5,000 opens", ready and time.time() - began < 15,
              f"{time.time() - began:.1f} s, longest freeze {worst()} ms")
        for _ in range(40):
            page.evaluate("() => { document.querySelector('#folder .pad').scrollTop += 500 }")
            page.wait_for_timeout(50)
        freeze = worst()
        check("it scrolls without freezing", freeze < 500, f"longest freeze {freeze} ms")
        page.click("nav >> text=Download")
        entries = [{"url": f"https://example.com/{i}", "id": str(i), "site": "x",
                    "title": f"Playlist video {i}"} for i in range(6000)]
        began = time.time()
        call("downloads.add", {"entries": entries, "options": {}})
        ready = wait(lambda: page.locator(".it").count() >= 6000, 60)
        freeze = worst()
        check("a queue of 6,000 appears", ready and freeze < 3000,
              f"{time.time() - began:.1f} s, longest freeze {freeze} ms")
        page.wait_for_timeout(3000)
        tree = [psutil.Process(pid), *psutil.Process(pid).children(recursive=True)]
        for x in tree:
            x.cpu_percent()
        page.wait_for_timeout(5000)
        busy = sum(x.cpu_percent() for x in tree if x.is_running()) / psutil.cpu_count()
        memory = sum(x.memory_info().rss for x in tree if x.is_running()) / 2 ** 20
        check("it rests when nothing happens", busy < 15, f"{busy:.0f}% of the processor, {memory:.0f} MB of memory")

    for part in (settings, files, copies, walls, downloading, thousands):
        try:                            # one broken screen must not hide the others
            part()
        except Exception as exc:
            check(part.__name__, False, str(exc))
            ImageGrab.grab().save(os.path.join(out, f"failed-{part.__name__}.png"))
            page.evaluate("() => document.querySelectorAll('dialog').forEach(d => d.close())")


def main(exe, out):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    os.makedirs(out, exist_ok=True)
    data = os.path.join(os.environ["LOCALAPPDATA"], "OnlineVideoManager")
    if os.path.exists(os.path.join(data, "settings.json")):
        sys.exit("This would change the settings of the app on this PC. It is meant for the build.")
    os.makedirs(data, exist_ok=True)
    folder = os.path.join(os.environ.get("RUNNER_TEMP") or out, "check videos")
    make_videos(folder)
    with open(os.path.join(data, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"workdir": folder, "geometry": "1000x700"}, f)
    with open(os.path.join(data, "scan_cache.json"), "w", encoding="utf-8") as f:
        f.write("{}")
    app = subprocess.Popen([exe, "--debug-port", str(PORT)])
    try:
        import urllib.request

        def up():
            try:
                return b"/ui/" in urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=2).read()
            except OSError:
                return False
        if not wait(up, 60):
            sys.exit("the app's window never opened")
        with sync_playwright() as p:
            use(p, folder, data, out, app.pid)
    except BaseException:
        ImageGrab.grab().save(os.path.join(out, "screen-when-it-failed.png"))
        raise
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)], capture_output=True)
    saved = sorted(os.listdir(data))
    check("only settings and helper programs are saved", set(saved) <= {"settings.json", "bin"}, str(saved))
    print(f"{len(failed)} failed" if failed else "all good", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(*map(os.path.abspath, sys.argv[1:3])))
