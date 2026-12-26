// Records what the wall shows: paints every tile onto a canvas 30 times a
// second, mixes the sound you can hear, and hands the video to the app in
// pieces. Only runs between pressing Record and Stop.
const Rec = (() => {
  const FPS = 30;
  let now = null;                          // the running recording
  const TYPES = ['video/mp4;codecs=avc1.640028,mp4a.40.2', 'video/mp4;codecs=avc1.42E01F,mp4a.40.2',
                 'video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm'];

  function paint(ctx, w, h) {
    const wall = Wall.stage.getBoundingClientRect(), k = w / wall.width;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.filter = 'none'; ctx.globalAlpha = 1;
    ctx.fillStyle = '#160f0c'; ctx.fillRect(0, 0, w, h);
    const color = Wall.COLORS[Wall.S.color] || 'none';
    for (const el of Wall.shownTiles()) {
      const r = el.getBoundingClientRect(), css = getComputedStyle(el), see = +css.opacity;
      if (see < 0.01 || r.width < 1 || r.right < wall.left || r.left > wall.right) continue;
      const x = (r.left - wall.left) * k, y = (r.top - wall.top) * k, tw = r.width * k, th = r.height * k;
      ctx.save();
      ctx.beginPath();
      const cut = (el.tile && el.tile.cut || 0) * tw;
      if (cut) ctx.rect(x + cut, y, tw - cut, th); else ctx.roundRect(x, y, tw, th, (parseFloat(css.borderTopLeftRadius) || 0) * k);
      ctx.clip();
      ctx.globalAlpha = see; ctx.fillStyle = '#000'; ctx.fillRect(x, y, tw, th);
      ctx.filter = color;
      for (const v of el.querySelectorAll('video')) {
        if (v.readyState < 2 || !v.videoWidth) continue;
        const b = v.getBoundingClientRect(), s = getComputedStyle(v);
        const vx = (b.left - wall.left) * k, vy = (b.top - wall.top) * k, vw = b.width * k, vh = b.height * k;
        ctx.globalAlpha = see * +s.opacity;
        const scale = (s.objectFit === 'contain' ? Math.min : Math.max)(vw / v.videoWidth, vh / v.videoHeight);
        const dw = v.videoWidth * scale, dh = v.videoHeight * scale;
        ctx.drawImage(v, vx + (vw - dw) / 2, vy + (vh - dh) / 2, dw, dh);
      }
      ctx.filter = 'none';
      if (el.classList.contains('titled')) {
        const t = el.querySelector('.title'), b = t.getBoundingClientRect();
        const bx = (b.left - wall.left) * k, by = (b.top - wall.top) * k, bw = b.width * k, bh = b.height * k;
        ctx.globalAlpha = see;
        ctx.fillStyle = 'rgba(22,15,12,.8)'; ctx.fillRect(bx, by, bw, bh);
        ctx.beginPath(); ctx.rect(bx, by, bw, bh); ctx.clip();
        ctx.fillStyle = '#f5dfb8'; ctx.font = `${12 * k}px Consolas, "DejaVu Sans Mono", monospace`; ctx.textBaseline = 'middle';
        ctx.fillText(t.textContent, bx + 8 * k, by + bh / 2);
      }
      ctx.restore();
    }
  }

  // Sound: tap each thing that can be heard, without changing how it plays.
  function hook(rec) {
    const heard = [...Wall.tiles.filter(t => t.cur && !t.cur.video.muted).map(t => t.cur.video),
                   ...(Wall.music.src && !Wall.music.paused ? [Wall.music] : [])];
    for (const [el, node] of rec.taps) if (!heard.includes(el)) { node.gain.disconnect(); rec.taps.delete(el); }
    for (const el of heard) {
      const tap = rec.taps.get(el);
      if (tap) { tap.gain.gain.value = Wall.S.vol; continue; }
      const tracks = (rec.streams.get(el) || rec.streams.set(el, el.captureStream()).get(el)).getAudioTracks();
      if (!tracks.length) continue;        // silent video, or not ready yet: the next look gets it
      const gain = rec.audio.createGain();
      gain.gain.value = Wall.S.vol;
      rec.audio.createMediaStreamSource(new MediaStream(tracks)).connect(gain).connect(rec.out);
      rec.taps.set(el, { gain });
    }
  }

  const base64 = blob => new Promise((ok, no) => {
    const r = new FileReader();
    r.onload = () => ok(r.result.slice(r.result.lastIndexOf(',') + 1)); r.onerror = no;
    r.readAsDataURL(blob);
  });

  async function start(win) {
    if (now) return null;
    const type = TYPES.find(t => MediaRecorder.isTypeSupported(t));
    const made = await OVM.call('multiplay.record_start', { ext: type.includes('mp4') ? 'mp4' : 'webm', win });
    if (!made) return null;
    const css = Wall.stage.getBoundingClientRect(), k = Math.min(devicePixelRatio || 1, 1920 / css.width);
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(css.width * k / 2) * 2; canvas.height = Math.round(css.height * k / 2) * 2;
    const ctx = canvas.getContext('2d', { alpha: false });
    const audio = new AudioContext(), out = audio.createMediaStreamDestination();
    const quiet = audio.createConstantSource();        // keeps the sound track running through silence
    const none = audio.createGain(); none.gain.value = 0; quiet.connect(none).connect(out); quiet.start();
    audio.resume();
    const rec = now = { id: made.id, path: made.path, audio, out, taps: new Map(), streams: new WeakMap(), began: performance.now(), sending: Promise.resolve(), failed: null };
    let last = 0, look = 0;
    const draw = t => {
      if (now !== rec) return;
      requestAnimationFrame(draw);
      if (t - last < 1000 / FPS - 4) return;
      last = t;
      paint(ctx, canvas.width, canvas.height);
      if (t - look > 200) { look = t; hook(rec); }
    };
    requestAnimationFrame(draw);
    const stream = new MediaStream([...canvas.captureStream(FPS).getVideoTracks(), ...out.stream.getAudioTracks()]);
    rec.recorder = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: Math.min(16e6, canvas.width * canvas.height * 6), audioBitsPerSecond: 160000 });
    rec.recorder.ondataavailable = e => {
      if (!e.data.size) return;
      rec.sending = rec.sending.then(async () => {
        if (!rec.failed) await OVM.call('multiplay.record_add', { id: rec.id, data: await base64(e.data) });
      }).catch(err => { rec.failed = err; if (now === rec && rec.onfail) rec.onfail(err); });
    };
    rec.recorder.start(1000);
    return rec;
  }

  async function stop() {
    const rec = now;
    if (!rec) return null;
    await new Promise(ok => { rec.recorder.onstop = ok; rec.recorder.stop(); });
    now = null;
    await rec.sending;
    rec.audio.close();
    const done = await OVM.job('multiplay.record_stop', { id: rec.id }).done;
    if (rec.failed) throw rec.failed;
    return done;
  }

  return { start, stop, get now() { return now; } };
})();
