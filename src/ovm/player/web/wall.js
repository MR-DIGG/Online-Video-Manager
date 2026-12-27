// The wall itself: picks videos, plays them in tiles and runs the ten modes.
// Knows nothing about the panel; panel.js changes `Wall.S` and calls in here,
// and listens with Wall.on(...). Nothing is saved: every new wall starts from
// defaults().
const Wall = (() => {
  const { grid, mosaic, spotlight, moveEdge, bestGrid } = Layout;
  const stage = document.getElementById('stage');
  const MAX_TILES = 40;                    // more decoders than this and most PCs stutter

  // ---------- settings ----------
  // Lengths are in seconds; 0 means "full length" / "no limit".
  const defaults = () => ({
    mode: 'collage',
    dur: { collage: 5, columns: 0, grid: 10, mosaic: 10, spotlight: 15, one: 0, echo: 20 },
    wallLen: 0, again: false, hidePause: true,
    sync: false, speed: 1, order: 'random', noRepeat: false, startAt: 'random',
    trans: 'fade', transLen: 0.6, gap: 6, round: 0, titles: 'off', color: 'none', fit: 'cover',
    audio: 'none', vol: 0.8,
    cov: 0.6, size: 0.3, sizeBy: 'area', vari: 0.5,
    cols: 3, gRows: 2, gCols: 3, mTiles: 8, small: 6, side: 'left',
    lanes: 3, driftSpeed: 60, driftDir: 'alternate',
    echo: 'tunnel', echoes: 8, delay: 0.15,
    bTiles: 6, every: 1, beatAll: false, bpm: 120, pulse: true, metronome: false,
    picks: [], view: 'slider',
    minLen: 0, maxLen: 0, shape: 'any', evenFolders: false,
  });
  const S = defaults();
  const COLORS = {
    none: 'none', bw: 'grayscale(1)', sepia: 'sepia(.9)',
    warm: 'sepia(.35) saturate(1.35) hue-rotate(-8deg)', cool: 'saturate(.9) hue-rotate(18deg) brightness(1.02)',
    vivid: 'saturate(1.8) contrast(1.1)', faded: 'saturate(.55) contrast(.85) brightness(1.1)',
    contrast: 'grayscale(1) contrast(1.6)', silent: 'grayscale(1) sepia(.35) contrast(1.25) brightness(1.05)', dim: 'brightness(.55)',
  };

  // ---------- events ----------
  const subs = {};
  const on = (k, fn) => (subs[k] = subs[k] || []).push(fn);
  const say = (k, d) => (subs[k] || []).forEach(fn => fn(d));

  // ---------- state ----------
  let files = [];                          // {path, rel, name, size, mtime, url, d, w, h, folder}
  let folders = [];                        // {name, files, weight}
  let tiles = [];
  let running = false, paused = false, ended = false, shown = true;
  let seed = Math.floor(Math.random() * 1e9);
  let elapsed = 0;
  let newest = null, picked = null, zoomed = null;
  let bigTile = null;
  let driftLanes = [];
  let history = [], histAt = -1;
  const compareAt = { z: 1, x: 0.5, y: 0.5, wipe: 0.5, front: 0 };
  const only = new Set();                   // chosen videos (paths); empty = all
  const hidden = new Set(), bad = new Set(), played = new Set();

  // ---------- one clock for everything ----------
  // Pausing stops the clock, so every timer freezes and later picks up again.
  let clock = 0, lastReal = performance.now();
  const timers = new Set();
  const later = (sec, fn) => { const t = { at: clock + Math.max(0, sec), fn }; timers.add(t); return t; };
  const cancel = t => { if (t) timers.delete(t); };
  const live = () => running && !paused && !ended && shown;
  function tick() {
    const real = performance.now(), dt = Math.min(1, (real - lastReal) / 1000);
    lastReal = real;
    if (!live()) return;
    clock += dt;
    for (const t of [...timers]) if (t.at <= clock && timers.delete(t)) t.fn();
    if (S.mode === 'drift') moveDrift(dt);
    if (S.mode === 'beat') watchBeat();
    if (S.mode === 'echo') drawEcho();
    if (S.mode === 'compare') keepInStep();
    elapsed += dt;
    if (elapsed >= wallLimit()) finish();
  }
  (function frame() { tick(); requestAnimationFrame(frame); })();
  setInterval(() => { if (performance.now() - lastReal > 400) tick(); }, 250);   // window covered up

  // ---------- which videos ----------
  const durOf = () => S.dur[S.mode] || 0;
  const wholeClips = () => !durOf();
  const usesClipLength = m => m in S.dur;
  const fitNow = () => S.mode === 'collage' ? 'cover' : S.mode === 'compare' ? 'contain' : S.fit;
  const aspectOf = f => f.w && f.h ? f.w / f.h : 0;
  function shapeOk(f) {
    const a = aspectOf(f);
    if (S.shape === 'any' || !a) return S.shape === 'any' || !f.sized;   // unknown: allow until measured
    return S.shape === 'wide' ? a > 1.15 : S.shape === 'tall' ? a < 0.87 : a >= 0.87 && a <= 1.15;
  }
  const allowed = f => (!only.size || only.has(f.path)) && !hidden.has(f) && !bad.has(f) && shapeOk(f)
    && !(S.minLen && f.d && f.d < S.minLen) && !(S.maxLen && f.d && f.d > S.maxLen)
    && (!f.folder || f.folder.weight > 0);
  const longEnough = f => !usesClipLength(S.mode) || !f.d || f.d >= durOf() * S.speed;
  function pool() {
    const ok = files.filter(allowed), fit = ok.filter(longEnough);
    return fit.length ? fit : ok;           // every clip too short: loop them instead
  }
  let cursor = 0;
  function pick(aspect) {
    let list = pool();
    if (!list.length) return null;
    const busy = new Set();
    tiles.forEach(t => { if (t.cur) busy.add(t.cur.file); if (t.next) busy.add(t.next.file); });
    let file;
    if (S.order !== 'random') {
      const sorted = files.slice().sort(S.order === 'newest' ? (a, b) => b.mtime - a.mtime
        : (a, b) => a.rel.localeCompare(b.rel, undefined, { numeric: true }));
      const ok = new Set(list);
      for (let i = 0; i < sorted.length && !file; i++) {
        const f = sorted[cursor++ % sorted.length];
        if (ok.has(f)) file = f;
      }
      return file || list[0];
    }
    if (S.noRepeat) {
      const fresh = list.filter(f => !played.has(f));
      if (fresh.length) list = fresh; else list.forEach(f => played.delete(f));
    }
    const free = list.filter(f => !busy.has(f));
    if (free.length) list = free;
    // Folder weights: first choose the folder, then a video in it.
    const by = new Map();
    list.forEach(f => by.set(f.folder, [...(by.get(f.folder) || []), f]));
    const mass = [...by].map(([g, fs]) => (g ? g.weight : 1) * (S.evenFolders ? 1 : fs.length));
    let r = Math.random() * mass.reduce((a, b) => a + b, 0), k = 0;
    while (k < mass.length - 1 && (r -= mass[k]) >= 0) k++;
    const from = [...by][k][1];
    const some = aspect ? 5 : 1;            // of a few, take the one that fits the tile best
    for (let i = 0, best = Infinity; i < some; i++) {
      const f = from[Math.floor(Math.random() * from.length)];
      const off = Math.abs(Math.log((aspectOf(f) || 16 / 9) / (aspect || 1)));
      if (!file || off < best) { file = f; best = off; }
    }
    played.add(file);
    return file;
  }
  function startOf(d) {                    // where in the video a clip begins
    const len = durOf() * S.speed, room = Math.max(0, d - len - 0.1);
    if (usesClipLength(S.mode) && !len) return 0;
    switch (S.startAt) {
      case 'beginning': return 0;
      case 'intro': return Math.min(room, d * 0.1);
      case 'middle': return Math.min(room, d / 2);
      default: return Math.random() * (len ? room : d * 0.8);
    }
  }

  // ---------- a clip: one <video> inside a tile ----------
  function clip(file, start, ready, failed) {
    const v = document.createElement('video');
    const c = { video: v, file, ready: false, dead: false, start: 0 };
    v.muted = true; v.playsInline = true; v.preload = 'auto';
    v.disablePictureInPicture = true;
    v.style.objectFit = fitNow();
    c.kill = () => {
      if (c.dead) return;
      c.dead = true; clearTimeout(c.slow);
      v.pause(); v.removeAttribute('src'); v.load(); v.remove();   // frees the decoder now
    };
    const fail = why => {
      if (c.dead || c.ready) return;
      c.kill();
      if (why === 'bad' && !bad.has(file)) { bad.add(file); say('problems'); }
      failed();
    };
    const done = () => {
      if (c.dead || c.ready) return;
      c.ready = true; clearTimeout(c.slow);
      ready(c);
    };
    v.addEventListener('loadedmetadata', () => {
      if (c.dead) return;
      if (!v.videoWidth) return fail('bad');              // only the sound can be decoded
      file.w = v.videoWidth; file.h = v.videoHeight; file.sized = true;
      if (isFinite(v.duration)) file.d = v.duration;
      c.start = typeof start === 'function' ? start(file.d || 0) : start;
      v.playbackRate = v.defaultPlaybackRate = S.speed;
      if (c.start > 0.05) { v.addEventListener('seeked', done, { once: true }); v.currentTime = c.start; }
      else if (v.readyState >= 2) done(); else v.addEventListener('loadeddata', done, { once: true });
    });
    v.addEventListener('error', () => { if (v.error) fail(v.error.code >= 3 ? 'bad' : 'slow'); });
    c.slow = setTimeout(() => fail('slow'), 15000);
    v.src = OVM.url(file.url);
    return c;
  }
  function play(c) {
    if (!live()) return;
    c.video.play().catch(e => {
      if (e.name !== 'NotAllowedError' || c.video.muted) return;
      c.video.muted = true; c.video.play().catch(() => {});        // sound needs a click first
      say('status', 'Click the wall once to allow sound');
    });
  }

  // ---------- tiles ----------
  let nextId = 1;
  function newTile(box) {
    const el = document.createElement('div');
    el.className = 'tile';
    el.innerHTML = '<div class="title"></div><div class="bar"></div><div class="grip"></div>';
    const t = { id: nextId++, el, box, cur: null, next: null, pinned: false, since: 0, fails: 0 };
    el.tile = t;
    stage.appendChild(el);
    tiles.push(t);
    if (box) place(t);
    say('tile', t);
    return t;
  }
  function dropTile(t, fade) {
    cancel(t.due); cancel(t.fetch); cancel(t.retry);
    t.gone = true;
    tiles = tiles.filter(x => x !== t);
    if (zoomed === t) zoomed = null;
    if (picked === t) picked = null;
    if (newest === t) newest = null;
    if (bigTile === t) bigTile = null;
    if (t.next) t.next.kill();
    const end = () => { if (t.cur) t.cur.kill(); t.el.remove(); };
    if (t.cur && fade) {
      t.cur.video.muted = true;
      t.el.classList.add('ghost');
      t.el.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 400, fill: 'forwards' }).onfinish = end;
    } else end();
  }
  const W = () => stage.clientWidth, H = () => stage.clientHeight;
  function pixels(b) {
    if (b.free) return { x: b.x * W(), y: b.y * H(), w: b.w * W(), h: b.w * W() / b.ar };
    const g = S.mode === 'echo' ? 0 : S.mode === 'compare' ? 6 * (S.view === 'side') : S.gap, w = W() - g, h = H() - g;
    return { x: g + b.x * w, y: g + b.y * h, w: Math.max(4, b.w * w - g), h: Math.max(4, b.h * h - g) };
  }
  function place(t) {
    const b = t === zoomed ? { x: 0, y: 0, w: W(), h: H() } : pixels(t.box);
    Object.assign(t.el.style, { left: b.x + 'px', top: b.y + 'px', width: b.w + 'px', height: b.h + 'px' });
    t.el.style.borderRadius = t === zoomed ? 0 : S.round + 'px';
    t.el.classList.toggle('narrow', b.w < 190);
    if (t.box.free) t.el.style.zIndex = t === zoomed ? '' : t.z || 1;
    // The resize grip sits on the corner nearest the middle: that edge can move.
    t.el.classList.toggle('gripL', !t.box.free && t.box.x + t.box.w > 0.999 && t.box.x > 0.001);
    t.el.classList.toggle('gripT', !t.box.free && t.box.y + t.box.h > 0.999 && t.box.y > 0.001);
  }
  const placeAll = () => tiles.forEach(t => { if (t.box) place(t); });
  const boxAspect = t => { const b = pixels(t.box); return b.w / b.h; };

  // Load the next clip out of sight, so changing over never shows black.
  function prepare(t, file, start) {
    if (t.next || t.gone) return;
    file = file || pick(S.mode === 'collage' ? 0 : boxAspect(t));
    if (!file) { if (!t.cur) say('empty'); return; }
    t.next = clip(file, start === undefined ? startOf : start, () => {
      t.fails = 0;
      if (t.waiting) change(t);
    }, () => {
      t.next = null;
      if (++t.fails < 200) t.retry = later(Math.min(2, t.fails * 0.05), () => prepare(t));
      if (!pool().length) say('empty');
    });
  }
  // Pinning keeps the video, except in Collage: there it keeps only the place.
  const frozen = t => t === zoomed || (t.pinned && S.mode !== 'collage');

  // Show the prepared clip now, or as soon as it is ready.
  function change(t) {
    if (t.gone) return;
    if (!t.next || !t.next.ready) { t.waiting = true; prepare(t); return; }
    t.waiting = false;
    const old = t.cur, c = t.cur = t.next;
    t.next = null; t.since = clock; newest = t;
    c.video.loop = frozen(t) || !wholeClips() || !usesClipLength(S.mode);
    if (S.mode === 'collage' && !t.pinned) moveCollage(t, old);
    else {
      t.el.insertBefore(c.video, t.el.querySelector('.title'));
      swapLook(t, old, c);
    }
    if (t.el.classList.contains('empty')) t.el.classList.remove('empty');
    showTitle(t);
    sound();
    play(c);
    schedule(t);
    say('changed', t);
  }
  function schedule(t, first) {
    cancel(t.due); cancel(t.fetch);
    t.due = t.fetch = null;
    const len = durOf();
    if (!usesClipLength(S.mode) || frozen(t)) return;
    if (!len) {                             // whole videos: watch for the end
      const v = t.cur && t.cur.video;
      if (v && !v.watched) {
        v.watched = true;
        v.addEventListener('timeupdate', () => {
          if (t.cur && t.cur.video === v && wholeClips() && !frozen(t) && v.duration - v.currentTime < 3 * S.speed) prepare(t);
        });
        v.addEventListener('ended', () => {
          if (!t.cur || t.cur.video !== v) return;
          if (frozen(t)) { v.currentTime = 0; play(t.cur); return; }
          if (S.mode === 'spotlight') { if (t === bigTile) rotate(); else { v.currentTime = 0; play(t.cur); } }
          else change(t);
        });
      }
      return;
    }
    if (S.mode === 'spotlight' || S.sync) return;               // changed by the wall, not by the tile
    const wait = first === undefined ? len : first;
    t.fetch = later(wait - Math.min(1.5, len * 0.6), () => prepare(t));
    t.due = later(wait, () => change(t));
  }

  // ---------- transitions ----------
  function swapLook(t, old, c) {
    let ms = S.transLen * 1000;
    if (S.mode === 'beat') ms = Math.min(ms, 180);
    if (S.mode === 'echo') ms = 0;           // the change travels through the echoes instead
    const kind = old ? S.trans : S.trans === 'cut' ? 'cut' : 'fade';
    const drop = () => { if (old) old.kill(); };
    if (old) old.video.muted = true;
    if (kind === 'cut' || ms < 30) return drop();
    const opt = { duration: ms, easing: kind === 'fade' ? 'linear' : 'cubic-bezier(.3,0,.2,1)' };
    let a;
    if (kind === 'slide') {
      a = c.video.animate([{ transform: 'translateX(100%)' }, { transform: 'none' }], opt);
      old.video.animate([{ transform: 'none' }, { transform: 'translateX(-100%)' }], { ...opt, fill: 'forwards' });
    } else if (kind === 'zoom') {
      a = c.video.animate([{ transform: 'scale(1.35)', opacity: 0 }, { transform: 'none', opacity: 1 }], opt);
    } else a = c.video.animate([{ opacity: 0 }, { opacity: 1 }], opt);
    a.onfinish = a.oncancel = drop;
  }

  // ---------- collage ----------
  // How many tiles make the sum of their areas about coverage x wall.
  function collageCount() {
    const w = S.size * W(), n = Math.round(S.cov * W() * H() / (w * w * 9 / 16));
    return Math.max(1, Math.min(n, MAX_TILES));
  }
  function collageBox(f) {
    const ar = aspectOf(f) || 16 / 9, scale = 1 + (Math.random() * 2 - 1) * S.vari;
    const ref = (S.size * W()) ** 2 * 9 / 16;      // a 16:9 tile at the chosen size
    let w = S.sizeBy === 'width' ? S.size * W() * scale
      : S.sizeBy === 'native' ? Math.sqrt(ref * ((f.w * f.h) / (1920 * 1080)) * ar) * scale
      : Math.sqrt(ref * ar) * scale;
    w = Math.max(60, w * Math.min(1, W() * 1.2 / w, H() * 1.2 / (w / ar)));
    const h = w / ar;                        // may hang partly off the wall, on purpose
    return { free: true, ar, w: w / W(),
             x: (Math.random() * (W() - w * 0.6) - w * 0.2) / W(), y: (Math.random() * (H() - h * 0.6) - h * 0.2) / H() };
  }
  let topZ = 1;
  function moveCollage(t, old) {
    if (old) {                               // the old clip fades where it was
      const g = t.el.cloneNode(false);
      g.className = 'tile ghost';
      g.appendChild(old.video);
      stage.appendChild(g);
      old.video.muted = true;
      const end = () => { old.kill(); g.remove(); };
      if (S.trans === 'cut') end();
      else g.animate([{ opacity: 1 }, { opacity: 0, transform: S.trans === 'zoom' ? 'scale(.8)' : 'none' }],
        { duration: S.transLen * 1000, fill: 'forwards' }).onfinish = end;
    }
    t.box = collageBox(t.cur.file);
    t.z = ++topZ % 4000 + 1;
    place(t);
    t.el.insertBefore(t.cur.video, t.el.querySelector('.title'));
    const from = { fade: { opacity: 0 }, slide: { opacity: 0, transform: 'translateY(18%)' }, zoom: { opacity: 0, transform: 'scale(.7)' } }[S.trans];
    if (from) t.el.animate([from, { opacity: 1, transform: 'none' }], { duration: S.transLen * 1000, easing: 'ease-out' });
  }

  // ---------- spotlight ----------
  function rotate() {
    cancel(spotTimer); cancel(spotFetch);
    const small = tiles.filter(t => t !== bigTile && !t.pinned && t.cur && t.cur.ready).sort((a, b) => a.since - b.since);
    if (small.length) {
      if (frozen(bigTile)) change(small[0]);           // the large one is pinned: refresh a small one
      else promote(small[0]);
    } else if (!frozen(bigTile)) change(bigTile);
    spotSchedule();
  }
  function promote(t) {
    const was = bigTile;
    if (!was || t === was) return;
    [t.box, was.box] = [was.box, t.box];
    bigTile = t;
    t.el.classList.add('top');
    setTimeout(() => t.el.classList.remove('top'), 800);
    place(t); place(was);
    if (t.cur) t.cur.video.loop = !wholeClips() || frozen(t);
    if (was.cur) was.cur.video.loop = true;
    sound(); markBig();
    if (!was.pinned) later(0.8, () => { if (was !== bigTile) change(was); });
  }
  let spotTimer = null, spotFetch = null;
  function spotSchedule() {
    cancel(spotTimer); cancel(spotFetch);
    const len = durOf();
    if (!len) { if (bigTile) schedule(bigTile); return; }
    spotFetch = later(len - Math.min(1.5, len / 2), () => { if (bigTile && !frozen(bigTile)) prepare(bigTile); });
    spotTimer = later(len, rotate);
  }
  const markBig = () => tiles.forEach(t => t.el.classList.toggle('big', S.mode === 'spotlight' && t === bigTile));

  // ---------- all tiles changing together ----------
  let groupTimer = null, groupFetch = null;
  const together = () => S.sync && durOf() && ['collage', 'columns', 'grid', 'mosaic'].includes(S.mode);
  function groupSchedule() {
    cancel(groupTimer); cancel(groupFetch);
    if (!together()) return;
    const len = durOf();
    groupFetch = later(len - Math.min(2, len * 0.6), () => tiles.forEach(t => { if (!frozen(t)) prepare(t); }));
    groupTimer = later(len, () => {
      const go = tiles.filter(t => !frozen(t)), until = clock + 1.5;
      // wait briefly for stragglers, so they really do change at the same moment
      (function check() {
        if (clock < until && go.some(t => !t.gone && !(t.next && t.next.ready))) { groupTimer = later(0.03, check); return; }
        go.forEach(change);
        groupSchedule();
      })();
    });
  }

  // ---------- drift ----------
  function buildDrift() {
    driftLanes = [];
    for (let i = 0; i < S.lanes; i++) {
      const right = S.driftDir === 'right' || (S.driftDir === 'alternate' && i % 2 === 1);
      driftLanes.push({ i, right, tiles: [], pace: 0.8 + 0.4 * Layout.random(seed + i)() });
    }
    moveDrift(0);
  }
  function moveDrift(dt) {
    const g = S.gap, laneH = (H() - g) / S.lanes, h = Math.max(20, laneH - g);
    for (const lane of driftLanes) {
      const step = S.driftSpeed * lane.pace * dt;
      // positions are measured along the direction of travel: 0 = where tiles leave
      lane.tiles.forEach(t => { t.pos -= step; });
      while (lane.tiles.length && lane.tiles[0].pos + lane.tiles[0].wide < -4) {
        if (lane.tiles[0] === zoomed) break;
        dropTile(lane.tiles.shift());
      }
      for (let guard = 0; guard < 20 && tiles.length < MAX_TILES; guard++) {
        const last = lane.tiles[lane.tiles.length - 1], edge = last ? last.pos + last.wide + g : g - lane.i * h * 0.35;
        if (edge > W() + S.driftSpeed * 2 + 60) break;            // the next one has 2 s to load
        const f = pick(0);
        if (!f) { if (!tiles.length) say('empty'); return; }
        const t = newTile(null);
        t.el.classList.add('drift', 'empty');
        t.pos = edge; t.wide = h * Math.min(2.4, Math.max(0.56, aspectOf(f) || 16 / 9));
        t.box = null; t.waiting = true;
        prepareDrift(t, f);
        lane.tiles.push(t);
      }
      for (const t of lane.tiles) {
        if (t === zoomed) continue;
        const x = lane.right ? W() - t.pos - t.wide : t.pos;
        Object.assign(t.el.style, { left: 0, top: g + lane.i * laneH + 'px', width: t.wide + 'px', height: h + 'px',
          transform: `translate3d(${x.toFixed(2)}px,0,0)`, borderRadius: S.round + 'px' });
        t.el.classList.toggle('narrow', t.wide < 190);
      }
    }
  }
  function prepareDrift(t, f) {
    t.next = clip(f, startOf, () => { if (!t.gone) change(t); }, () => {
      t.next = null;
      const other = t.gone ? null : pick(0);
      if (other && ++t.fails < 50) t.retry = later(0.1, () => prepareDrift(t, other));
    });
  }

  // ---------- echo ----------
  // One tile: its video plays underneath, and this canvas on top shows it.
  let echoCanvas = null;
  function drawEcho() {
    const t = tiles[0];
    if (!t || !t.cur) return;
    if (!echoCanvas || echoCanvas.parentNode !== t.el) {
      echoCanvas = document.createElement('canvas');
      t.el.insertBefore(echoCanvas, t.el.querySelector('.title'));
      Echo.reset();
    }
    const k = Math.min(devicePixelRatio || 1, 1920 / t.el.clientWidth), w = Math.round(t.el.clientWidth * k), h = Math.round(t.el.clientHeight * k);
    if (!w || !h) return;
    if (echoCanvas.width !== w || echoCanvas.height !== h) { echoCanvas.width = w; echoCanvas.height = h; }
    Echo.draw(echoCanvas, t.cur.video, clock, { style: S.echo, count: S.echoes, delay: S.delay, whole: S.fit === 'contain' });
  }

  // ---------- compare ----------
  // Two to four copies held at the same moment. `t.nudge` shifts one copy, for
  // when it starts a little earlier or later than the others.
  const longest = () => tiles.filter(t => t.cur).sort((a, b) => (b.cur.video.duration || 0) - (a.cur.video.duration || 0))[0];
  let stepAt = 0;
  function keepInStep() {
    if (clock - stepAt < 0.2) return;
    stepAt = clock;
    const lead = longest();
    if (!lead || lead.cur.video.seeking) return;
    const m = lead.cur.video, now = m.currentTime - lead.nudge;
    for (const t of tiles) {
      if (t === lead || !t.cur) continue;
      const v = t.cur.video, want = now + t.nudge, end = v.duration;
      if (v.seeking || !isFinite(end)) continue;
      if (want < 0 || want >= end - 0.05) { if (!v.paused) v.pause(); continue; }   // waits for the longer copy
      const off = want - v.currentTime;
      if (v.paused) play(t.cur);
      if (Math.abs(off) > 0.5) { v.currentTime = want; v.playbackRate = S.speed; }
      else v.playbackRate = Math.abs(off) < 0.012 ? S.speed : S.speed * (1 + Math.max(-0.15, Math.min(0.15, off * 1.5)));
    }
    say('position', { now, length: m.duration });
  }
  function buildCompare() {
    const list = S.picks.map(p => files.find(f => f.path === p)).filter(Boolean).slice(0, 4);
    S.picks = list.map(f => f.path);
    Object.assign(compareAt, { z: 1, x: 0.5, y: 0.5, wipe: 0.5, front: 0 });
    if (list.length < 2) { say('compare'); say('empty'); return; }
    if (S.view === 'slider' && list.length > 2) S.view = 'side';
    let left = list.length;
    list.forEach((f, i) => {
      const t = newTile({ x: 0, y: 0, w: 1, h: 1 });
      t.nudge = 0; t.file = f; t.letter = 'ABCD'[i];
      const go = () => {
        if (--left) return;
        tiles.filter(x => x.next && x.next.ready).forEach(change);
        const m = longest();
        if (m) m.cur.video.addEventListener('ended', () => { if (live()) seek(0); });
        tiles.forEach(x => { if (x.cur) x.cur.video.loop = false; });
        arrangeCompare();
      };
      t.next = clip(f, 0, go, () => { t.next = null; t.failed = true; go(); });
    });
    arrangeCompare();
  }
  function arrangeCompare() {
    if (S.mode !== 'compare' || !tiles.length) return;
    const side = S.view === 'side', shape = tiles.map(t => aspectOf(t.file)).filter(Boolean);
    const { rows, cols } = bestGrid(tiles.length, W() / H(), shape.length ? shape.reduce((a, b) => a + b) / shape.length : 16 / 9);
    grid(rows, cols).slice(0, tiles.length).forEach((b, i) => { tiles[i].box = side ? b : { x: 0, y: 0, w: 1, h: 1 }; place(tiles[i]); showTitle(tiles[i]); });
    zoomCompare();
  }
  function seek(sec) {
    tiles.forEach(t => {
      if (!t.cur) return;
      const v = t.cur.video;
      v.currentTime = Math.max(0, Math.min(sec + t.nudge, (v.duration || 0) - 0.05));
      play(t.cur);
    });
    const m = longest();
    if (m) say('position', { now: sec, length: m.cur.video.duration });
  }
  function nudge(t, by) {
    t.nudge = Math.round((t.nudge + by) * 100) / 100;
    const lead = longest();
    if (t === lead) tiles.forEach(x => { if (x !== t && x.cur) x.cur.video.currentTime = Math.max(0, lead.cur.video.currentTime - lead.nudge + x.nudge); });
    else if (t.cur && lead) t.cur.video.currentTime = Math.max(0, lead.cur.video.currentTime - lead.nudge + t.nudge);
    say('compare');
  }
  function zoomCompare(c) {
    Object.assign(compareAt, c);
    const { z, x, y, wipe, front } = compareAt;
    tiles.forEach((t, i) => {
      const v = (t.cur || {}).video;
      if (v) { v.style.transformOrigin = '0 0'; v.style.transform = z > 1 ? `scale(${z}) translate(${-x * 100 * (1 - 1 / z)}%, ${-y * 100 * (1 - 1 / z)}%)` : ''; }
      t.el.style.clipPath = S.view === 'slider' && i === 1 ? `inset(0 0 0 ${wipe * 100}%)` : '';
      t.el.style.visibility = S.view === 'flip' && i !== front ? 'hidden' : '';
      t.el.style.zIndex = S.view === 'slider' && i === 1 ? 2 : '';
      t.el.classList.toggle('right', S.view === 'slider' && i === 1);
    });
    say('compare');
  }
  const flip = () => { if (tiles.length) zoomCompare({ front: (compareAt.front + 1) % tiles.length }); };

  // ---------- beat ----------
  const music = new Audio();
  music.loop = true;
  let beats = [], beatAt = 0, lastMusic = 0, nextBeat = 0, beatCount = 0;
  function watchBeat() {
    if (S.metronome) clicks();
    if (music.src && beats.length) {
      const now = music.currentTime;
      if (now < lastMusic - 0.5 || now > lastMusic + 1.5) beatAt = beats.findIndex(b => b > now);   // looped or jumped
      lastMusic = now;
      if (beatAt < 0) return;
      let hit = false;
      while (beatAt < beats.length && beats[beatAt] <= now) { beatAt++; hit = true; }
      if (hit) onBeat();
    } else if (clock >= nextBeat) {
      nextBeat = Math.max(nextBeat, clock - 0.1) + 60 / S.bpm;
      onBeat();
    }
  }
  // Metronome: clicks are booked slightly ahead on the sound card's own clock,
  // so they stay even when the picture is busy. Every fourth is higher.
  let sounder = null, booked = -1;
  function clicks() {
    let wait, id, n;
    if (music.src && beats.length) {
      const now = music.currentTime;
      n = beats.findIndex(b => b > now + 0.005);
      if (n < 0 || music.paused) return;
      wait = beats[n] - now; id = beats[n];
    } else { wait = nextBeat - clock; id = nextBeat; n = beatCount; }
    if (wait > 0.12 || Math.abs(id - booked) < 0.05) return;
    booked = id;
    if (!sounder) sounder = new AudioContext();
    sounder.resume();
    const at = sounder.currentTime + Math.max(0, wait), o = sounder.createOscillator(), g = sounder.createGain();
    o.frequency.value = n % 4 ? 1000 : 1500;
    g.gain.setValueAtTime(0.0001, at);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, S.vol * 0.6), at + 0.002);
    g.gain.exponentialRampToValueAtTime(0.0001, at + 0.06);
    o.connect(g).connect(sounder.destination);
    o.start(at); o.stop(at + 0.07);
    say('click');
  }
  function onBeat() {
    say('beat');
    if (S.pulse) stage.animate([{ transform: 'scale(1.012)' }, { transform: 'none' }], { duration: 180, easing: 'ease-out' });
    if (beatCount++ % S.every) return;
    const ready = tiles.filter(t => t.next && t.next.ready && !frozen(t)).sort((a, b) => a.since - b.since);
    // one tile: not always the oldest, or the eye learns the order
    const go = S.beatAll ? ready : ready.length ? [ready[Math.floor(Math.random() * Math.min(3, ready.length))]] : [];
    go.forEach(t => { change(t); prepare(t); });
  }
  async function setMusic(file) {
    music.pause();
    if (music.src) URL.revokeObjectURL(music.src);
    beats = []; lastMusic = 0; beatAt = 0;
    if (!file) { music.removeAttribute('src'); music.load(); sound(); say('music', null); return; }
    music.src = URL.createObjectURL(file);
    say('music', { name: file.name, finding: true });
    sound();
    if (live()) music.play().catch(() => say('status', 'This music file can’t be played'));
    try {
      if (file.size > 150e6) throw new Error('too big');
      const data = await file.arrayBuffer();
      const pcm = await new OfflineAudioContext(1, 1, 11025).decodeAudioData(data);   // low rate: beats don't need more
      if (pcm.duration > 1800) throw new Error('too long');
      const x = new Float32Array(pcm.length);
      for (let ch = 0; ch < pcm.numberOfChannels; ch++) { const d = pcm.getChannelData(ch); for (let i = 0; i < x.length; i++) x[i] += d[i]; }
      const worker = new Worker('beat-worker.js');
      const found = await new Promise((ok, no) => {
        worker.onmessage = m => ok(m.data); worker.onerror = no;
        worker.postMessage({ x, sr: pcm.sampleRate }, [x.buffer]);
      }).finally(() => worker.terminate());
      if (!music.src) return;
      beats = found.beats;
      beatAt = Math.max(0, beats.findIndex(b => b > music.currentTime));
      say('music', { name: file.name, bpm: found.bpm, beats: beats.length });
    } catch (e) {
      say('music', { name: file.name, failed: e.message });
    }
  }

  // ---------- building the wall ----------
  function boxesFor() {
    const a = W() / H();
    switch (S.mode) {
      case 'columns': return grid(1, S.cols);
      case 'grid': return grid(S.gRows, S.gCols);
      case 'mosaic': return mosaic(S.mTiles, a, seed);
      case 'spotlight': return spotlight(S.small, S.side);
      case 'one': return grid(1, 1);
      case 'echo': return grid(1, 1);
      case 'beat': return mosaic(S.bTiles, a, seed);
      default: return [];
    }
  }
  function clearTimers() {
    booked = -1;
    [spotTimer, spotFetch, groupTimer, groupFetch].forEach(cancel);
  }
  let builtMode = null;
  // Fresh clips everywhere. Pinned tiles stay as they are if the mode does.
  function rebuild() {
    ended = false; running = true;
    clearTimers();
    if (zoomed) enlarge(null);
    const keep = builtMode === S.mode && !['drift', 'compare'].includes(S.mode) ? tiles.filter(t => t.pinned && t.cur) : [];
    tiles.slice().forEach(t => { if (!keep.includes(t)) dropTile(t); });
    [...stage.querySelectorAll('.ghost')].forEach(g => { g.querySelectorAll('video').forEach(v => { v.removeAttribute('src'); v.load(); }); g.remove(); });
    builtMode = S.mode;
    stage.dataset.mode = S.mode;
    driftLanes = [];
    applyLook();
    if (!files.length) { say('empty'); say('state'); return; }
    if (S.mode === 'drift') buildDrift();
    else if (S.mode === 'compare') buildCompare();
    else if (S.mode === 'collage') {
      const n = Math.max(collageCount(), keep.length), first = Math.min(durOf() || 5, S.wallLen || 5, 4);
      for (let i = keep.length; i < n; i++) {
        const t = newTile({ free: true, ar: 16 / 9, x: 0, y: 0, w: 0.1 });
        later(together() ? 0 : first * i / n, () => change(t));
      }
    } else {
      const boxes = boxesFor(), old = keep.slice();
      tiles = [];
      boxes.forEach(b => {
        const k = old.findIndex(t => Math.hypot(t.box.x - b.x, t.box.y - b.y) < 0.01);
        if (k >= 0) { const t = old.splice(k, 1)[0]; t.box = b; tiles.push(t); place(t); } else newTile(b);
      });
      old.forEach(t => { const spare = tiles.find(x => !x.pinned); if (spare) { t.box = spare.box; dropTile(spare); tiles.push(t); place(t); } else dropTile(t); });
      if (S.mode === 'spotlight') { bigTile = tiles.reduce((a, t) => t.box.w * t.box.h > a.box.w * a.box.h ? t : a); markBig(); }
      tiles.forEach((t, i) => { if (!t.cur) { t.first = i; change(t); } });
    }
    if (S.mode === 'beat') { nextBeat = clock + 60 / S.bpm; beatCount = 0; tiles.forEach(t => later(1, () => prepare(t))); }
    if (S.mode === 'spotlight') spotSchedule();
    groupSchedule();
    sound();
    say('state');
  }
  // "In turn": spread the first changes out, so tiles change one after another.
  on('changed', t => {
    if (t.first === undefined) return;
    const len = durOf(), n = tiles.length;
    if (len && !S.sync && n > 1 && ['grid', 'mosaic', 'columns'].includes(S.mode)) schedule(t, len * (t.first + 1) / n);
    delete t.first;
  });
  // The layout changed but the clips can stay.
  function relayout() {
    if (!running || ended) return;
    if (S.mode === 'compare') return arrangeCompare();
    if (['collage', 'drift'].includes(S.mode)) return rebuild();
    if (zoomed) enlarge(null);
    const boxes = boxesFor();
    if (S.mode === 'spotlight' && bigTile) tiles = [bigTile, ...tiles.filter(t => t !== bigTile)];
    tiles.slice(boxes.length).forEach(t => dropTile(t));
    boxes.forEach((b, i) => { if (tiles[i]) { tiles[i].box = b; place(tiles[i]); } else change(newTile(b)); });
    if (S.mode === 'beat') tiles.forEach(t => prepare(t));
    markBig(); groupSchedule(); say('state');
  }
  function setMode(m) {
    if (S.mode === m && running && !ended) return;
    S.mode = m; elapsed = 0;
    if (m === 'one') { history = []; histAt = -1; }
    if (running) rebuild();
    say('settings');
  }
  function start() { elapsed = 0; paused = false; rebuild(); resumeAll(); }
  function reshuffle() { seed = Math.floor(Math.random() * 1e9); start(); }
  function stop() {
    running = false; ended = false; clearTimers(); timers.clear();
    tiles.slice().forEach(t => dropTile(t));
    music.pause(); say('state');
  }
  function finish() {
    if (S.again) { seed++; elapsed = 0; rebuild(); return; }
    ended = true; elapsed = 0;
    clearTimers(); timers.clear();
    tiles.slice().forEach(t => dropTile(t, true));
    music.pause();
    say('state');
  }
  function fullLength() { return pool().reduce((m, f) => Math.max(m, f.d || 0), 0); }
  function wallLimit() {
    if (S.wallLen) return S.wallLen;
    if (S.mode !== 'collage') return Infinity;
    return files.every(f => f.d !== undefined) ? fullLength() || Infinity : Infinity;
  }

  // ---------- pause ----------
  function resumeAll() {
    tiles.forEach(t => { if (t.cur) play(t.cur); });
    if (music.src && usesMusic()) music.play().catch(() => {});
  }
  function pauseAll() { stage.querySelectorAll('video').forEach(v => v.pause()); music.pause(); }   // clips fading out too
  function togglePause(to) {
    if (!running || ended) { if (to !== true) start(); return; }
    paused = to === undefined ? !paused : to;
    if (paused) pauseAll(); else resumeAll();
    say('state');
  }
  function setVisible(v) {
    if (shown === v) return;
    shown = v;
    if (!running || ended || paused) return;
    if (v) resumeAll(); else pauseAll();
  }

  // ---------- things you do to one tile ----------
  function pin(t) {
    t.pinned = !t.pinned;
    if (t.cur) t.cur.video.loop = frozen(t) || !wholeClips() || !usesClipLength(S.mode);
    if (S.mode !== 'collage') { if (t.pinned) { cancel(t.due); cancel(t.fetch); } else schedule(t); }
    say('tile', t);
  }
  function skip(t) {
    if (S.mode === 'drift') { t.waiting = true; if (!t.next) { const f = pick(0); if (f) prepareDrift(t, f); } return; }
    if (S.mode === 'one') return step(1);
    change(t);
    if (S.mode === 'beat') prepare(t);
    if (t === bigTile && S.mode === 'spotlight') spotSchedule();
  }
  function hide(t) {
    if (!t.cur) return;
    hidden.add(t.cur.file);
    const same = tiles.filter(x => x.cur && x.cur.file === t.cur.file);
    tiles.forEach(x => { if (x.next && hidden.has(x.next.file)) { x.next.kill(); x.next = null; } x.waiting = false; });
    if (t === zoomed) enlarge(null);
    same.forEach(x => { if (S.mode !== 'collage') x.pinned = false; skip(x); say('tile', x); });
    say('problems');
  }
  function setOnly(paths) { only.clear(); paths.forEach(p => only.add(p)); }
  function unhide() { hidden.clear(); say('problems'); }
  function enlarge(t) {
    const was = zoomed;
    zoomed = t && t !== was ? t : null;
    if (was && !was.gone) {
      was.el.classList.remove('zoomed');
      if (was.box) place(was); else was.el.style.removeProperty('width');
      if (was.cur) { was.cur.video.style.objectFit = fitNow(); was.cur.video.loop = frozen(was) || !wholeClips() || !usesClipLength(S.mode); }
      schedule(was);
    }
    if (zoomed) {
      cancel(t.due); cancel(t.fetch);
      t.el.classList.add('zoomed');
      if (t.box) place(t);
      else Object.assign(t.el.style, { left: 0, top: 0, width: W() + 'px', height: H() + 'px', transform: 'none' });
      if (t.cur) { t.cur.video.style.objectFit = 'contain'; t.cur.video.loop = true; }
    }
    sound(); say('tile', t || was);
  }
  function listen(t) {                      // the speaker button on a tile
    if (S.audio === 'picked' && picked === t) { S.audio = 'none'; picked = null; }
    else { S.audio = 'picked'; picked = t; }
    sound(); say('settings');
  }
  function step(dir) {                      // One by one: back and forward
    const t = tiles[0];
    if (S.mode !== 'one' || !t) return;
    if (t.next) { t.next.kill(); t.next = null; }
    t.waiting = false;
    const f = dir < 0 ? history[histAt - 1] : history[histAt + 1];
    if (dir < 0 && !f) { if (t.cur) t.cur.video.currentTime = 0; return; }
    if (f) { histAt += dir; t.fromHistory = true; prepare(t, f); }
    change(t);
  }
  on('changed', t => {
    if (S.mode !== 'one') return;
    if (t.fromHistory) { t.fromHistory = false; return; }
    history = [...history.slice(0, histAt + 1), t.cur.file].slice(-200);
    histAt = history.length - 1;
  });

  // ---------- sound ----------
  const usesMusic = () => S.audio === 'music' || S.mode === 'beat';
  function audible(t) {
    if (!t.cur || S.audio === 'none' || S.audio === 'music' || (S.mode === 'beat' && music.src)) return false;
    if (zoomed) return t === zoomed;
    if (S.audio === 'all') return true;
    if (S.mode === 'compare') return picked && tiles.includes(picked) ? t === picked : t === tiles[0];
    if (S.audio === 'newest') return t === newest;
    if (S.audio === 'picked') return t === picked;
    if (S.mode === 'spotlight') return t === bigTile;
    return t === biggest();                 // "spotlight" elsewhere: the largest tile
  }
  function biggest() {
    let best = null, area = 0;
    for (const t of tiles) { if (!t.cur) continue; const a = t.el.offsetWidth * t.el.offsetHeight; if (a > area + 1) { area = a; best = t; } }
    return best;
  }
  function sound() {
    for (const t of tiles) {
      const yes = audible(t);
      t.el.classList.toggle('loud', yes);
      if (t.cur) { t.cur.video.muted = !yes; t.cur.video.volume = S.vol; }
    }
    music.volume = S.vol;
    if (music.src && usesMusic() && live()) { if (music.paused) music.play().catch(() => {}); } else if (!music.paused) music.pause();
    say('sound');
  }

  // ---------- look ----------
  function showTitle(t) {
    const el = t.el.querySelector('.title');
    cancel(t.titleOff);
    if (!t.cur) return;
    const f = t.cur.file;
    el.textContent = S.mode === 'compare' ? t.letter : f.name.replace(/\.[^.]+$/, '');
    t.el.classList.toggle('titled', S.titles !== 'off' || S.mode === 'compare');
    if (S.titles === 'start' && S.mode !== 'compare') t.titleOff = later(3, () => t.el.classList.remove('titled'));
  }
  function applyLook() {
    stage.style.setProperty('--color', COLORS[S.color] || 'none');
    tiles.forEach(t => {
      if (t.cur && t !== zoomed) t.cur.video.style.objectFit = fitNow();
      showTitle(t);
    });
    if (S.mode === 'compare') arrangeCompare(); else placeAll();
  }
  function applySpeed() {
    tiles.forEach(t => [t.cur, t.next].forEach(c => { if (c) c.video.playbackRate = c.video.defaultPlaybackRate = S.speed; }));
  }
  function applyClipLength() {
    if (!running || ended) return;
    if (S.mode === 'collage') return rebuild();
    const n = tiles.length;
    tiles.forEach((t, i) => {
      if (!t.cur) return;
      t.cur.video.loop = frozen(t) || !wholeClips() || !usesClipLength(S.mode);
      schedule(t, durOf() * (i + 1) / n);
    });
    if (S.mode === 'spotlight') spotSchedule();
    groupSchedule();
  }

  // ---------- dragging ----------
  const canArrange = () => ['collage', 'columns', 'grid', 'mosaic', 'spotlight', 'beat'].includes(S.mode);
  stage.addEventListener('pointerdown', e => {
    if (e.button || !running) return;
    if (S.mode === 'compare') return dragCompare(e);
    const el = e.target.closest('.tile'), t = el && el.tile;
    if (!t || t === zoomed || e.target.closest('.bar') || !canArrange()) return;
    e.preventDefault();
    const grip = e.target.classList.contains('grip'), x0 = e.clientX, y0 = e.clientY;
    const from = tiles.map(x => x.box), me = tiles.indexOf(t), start = { ...t.box }, px = pixels(t.box);
    const left = t.el.classList.contains('gripL'), top = t.el.classList.contains('gripT');
    let moving = false, over = null;
    const move = ev => {
      const dx = ev.clientX - x0, dy = ev.clientY - y0;
      if (!moving) {
        if (Math.hypot(dx, dy) < 5) return;
        moving = true;
        stage.classList.add('dragging');
        t.el.setPointerCapture(e.pointerId);
      }
      if (t.gone || S.mode !== builtMode) return stopDrag();
      if (t.box.free) {
        if (!t.pinned) { t.pinned = true; say('tile', t); }       // you put it there: it keeps that place
        t.box = grip ? { ...start, w: Math.max(0.05, start.w + Math.max(dx, dy * start.ar) / W()) }
          : { ...start, x: start.x + dx / W(), y: start.y + dy / H() };
        t.z = 5000; place(t);
      } else if (grip) {
        let b = moveEdge(from, me, 'x', !left, (left ? start.x : start.x + start.w) + dx / W(), 0.08);
        b = moveEdge(b, me, 'y', !top, (top ? start.y : start.y + start.h) + dy / H(), 0.1);
        tiles.forEach((x, i) => { x.box = b[i]; place(x); });
      } else {
        t.el.classList.add('lifted');
        t.el.style.left = px.x + dx + 'px'; t.el.style.top = px.y + dy + 'px';
        t.el.style.pointerEvents = 'none';
        const hit = document.elementFromPoint(ev.clientX, ev.clientY), o = hit && hit.closest('.tile');
        t.el.style.pointerEvents = '';
        if (over) over.el.classList.remove('target');
        over = o && o.tile && o.tile !== t ? o.tile : null;
        if (over) over.el.classList.add('target');
      }
    };
    const stopDrag = () => {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', stopDrag); window.removeEventListener('pointercancel', stopDrag);
      stage.classList.remove('dragging');
      t.el.classList.remove('lifted');
      if (over) {
        over.el.classList.remove('target');
        if (S.mode === 'spotlight' && (over === bigTile || t === bigTile)) bigTile = over === bigTile ? t : over;
        [t.box, over.box] = [over.box, t.box];
        place(over); markBig(); sound();
      }
      if (moving && !t.gone && t.box) place(t);
    };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', stopDrag); window.addEventListener('pointercancel', stopDrag);
  });
  stage.addEventListener('dblclick', e => {
    const el = e.target.closest('.tile'), t = el && el.tile;
    if (!t || e.target.closest('.bar') || S.mode === 'compare') return;
    if (S.mode === 'spotlight' && t !== bigTile && t !== zoomed) { promote(t); spotSchedule(); } else enlarge(t);
  });
  function dragCompare(e) {
    if (e.target.closest('.bar')) return;
    const x0 = e.clientX, y0 = e.clientY, from = { ...compareAt }, r = stage.getBoundingClientRect();
    const wiping = S.view === 'slider' && (from.z === 1 || Math.abs((x0 - r.left) / r.width - from.wipe) < 0.03);
    e.preventDefault();
    const move = ev => {
      if (wiping) zoomCompare({ wipe: Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)) });
      else if (from.z > 1) {
        const b = tiles[0].el.getBoundingClientRect(), k = from.z - 1, lim = n => Math.max(0, Math.min(1, n));
        zoomCompare({ x: lim(from.x - (ev.clientX - x0) / b.width / k), y: lim(from.y - (ev.clientY - y0) / b.height / k) });
      }
    };
    const up = ev => {
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up);
      if (S.view === 'flip' && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 5) flip();
    };
    if (wiping) move(e);
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up);
  }
  stage.addEventListener('wheel', e => {
    if (S.mode !== 'compare' || !tiles.length) return;
    e.preventDefault();
    const el = e.target.closest('.tile') || (tiles[0] && tiles[0].el);
    if (!el) return;
    // zoom about the pointer, the same spot in every copy
    const r = el.getBoundingClientRect(), px = (e.clientX - r.left) / r.width, py = (e.clientY - r.top) / r.height;
    const { z, x, y } = compareAt, to = Math.max(1, Math.min(12, z * (e.deltaY < 0 ? 1.25 : 0.8)));
    if (to === 1) return zoomCompare({ z: 1, x: 0.5, y: 0.5 });
    const spot = (p, o) => (p + o * (z - 1)) / z, lim = n => Math.max(0, Math.min(1, n));
    zoomCompare({ z: to, x: lim((spot(px, x) * to - px) / (to - 1)), y: lim((spot(py, y) * to - py) / (to - 1)) });
  }, { passive: false });
  new ResizeObserver(() => { if (S.mode === 'compare') arrangeCompare(); else placeAll(); }).observe(stage);

  // ---------- files from the app ----------
  function setFiles(list, keep) {
    const old = new Map(files.map(f => [f.path, f])), weights = new Map(folders.map(g => [g.name, g.weight]));
    files = list.map(f => old.has(f.path) && old.get(f.path).size === f.size ? Object.assign(old.get(f.path), { rel: f.rel, url: f.url }) : f);
    const by = new Map();
    files.forEach(f => {
      const name = f.rel.includes('/') ? f.rel.slice(0, f.rel.lastIndexOf('/')) : 'Top folder';
      if (!by.has(name)) by.set(name, { name, files: [], weight: weights.has(name) ? weights.get(name) : 1 });
      by.get(name).files.push(f); f.folder = by.get(name);
    });
    folders = [...by.values()].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    const now = new Set(files);
    [hidden, bad, played].forEach(s => s.forEach(f => { if (!now.has(f)) s.delete(f); }));
    if (!keep) cursor = 0;
    say('files');
  }

  // Back to a wall nobody has touched.
  function reset() {
    stop();
    Object.assign(S, defaults());
    hidden.clear(); played.clear(); only.clear(); picked = null; folders = [];
    files.forEach(f => { f.folder = null; });
    setMusic(null);
    say('settings');
  }

  return {
    S, COLORS, on, stage, music, start, stop, reshuffle, rebuild, relayout, togglePause, setVisible, setMode, setFiles, setMusic,
    setOnly, only, pin, skip, hide, unhide, enlarge, listen, step, seek, zoomCompare, flip, nudge, defaults, reset, longest, sound, applyLook, applySpeed, applyClipLength, pool, placeAll,
    fullLength, wallLimit, durOf, usesClipLength, resetElapsed: () => { elapsed = 0; },
    get files() { return files; }, get folders() { return folders; }, get tiles() { return tiles; },
    get hidden() { return hidden; }, get bad() { return bad; }, get running() { return running; }, get paused() { return paused; },
    get ended() { return ended; }, get elapsed() { return elapsed; }, get zoomed() { return zoomed; }, get compareAt() { return compareAt; },
    get picked() { return picked; }, get beats() { return beats; }, get big() { return bigTile; },
  };
})();
