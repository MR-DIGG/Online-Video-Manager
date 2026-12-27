// Echo: one video, with its own last few seconds drawn into the picture.
// Only one video is decoded; the past comes from small pictures kept in
// memory, so every echo is exactly in step and nothing has to load.
const Echo = (() => {
  const MAX_FRAMES = 150, MAX_PIXELS = 40e6;      // about 160 MB of picture memory at most
  let ring = [], head = -1, size = '', times = [];

  function reset() { ring = []; times = []; head = -1; size = ''; }

  // Draw `src` over the whole w x h area, cropped to fill it or fitted inside.
  function cover(ctx, src, sw, sh, w, h, whole) {
    const k = (whole ? Math.min : Math.max)(w / sw, h / sh);
    if (whole) { ctx.fillStyle = '#000'; ctx.fillRect(0, 0, w, h); }
    ctx.drawImage(src, (w - sw * k) / 2, (h - sh * k) / 2, sw * k, sh * k);
  }

  function remember(video, now, w, h, span, whole) {
    const fps = Math.min(30, MAX_FRAMES / span), slots = Math.ceil(span * fps) + 2;
    const k = Math.min(1, Math.sqrt(MAX_PIXELS / slots / (w * h))), fw = Math.max(2, Math.round(w * k)), fh = Math.max(2, Math.round(h * k));
    if (size !== `${fw}x${fh}x${slots}`) {
      reset(); size = `${fw}x${fh}x${slots}`;
      ring = Array.from({ length: slots }, () => null);
    }
    if (head >= 0 && now - times[head] < 1 / fps - 0.004) return;
    head = (head + 1) % slots;
    const c = ring[head] || (ring[head] = Object.assign(document.createElement('canvas'), { width: fw, height: fh }));
    cover(c.getContext('2d', { alpha: false }), video, video.videoWidth, video.videoHeight, fw, fh, whole);
    times[head] = now;
  }
  function at(when) {                      // the picture from that moment, or the oldest there is
    let i = head;
    for (let n = 1; n < ring.length; n++) {
      if (times[i] <= when) break;
      const j = (i - 1 + ring.length) % ring.length;
      if (!ring[j] || times[j] > times[i]) break;
      i = j;
    }
    return ring[i];
  }

  // style: tunnel | trails | ripple | strips
  function draw(canvas, video, now, { style, count, delay, whole }) {
    if (video.readyState < 2 || !video.videoWidth) return;
    const ctx = canvas.getContext('2d', { alpha: false }), w = canvas.width, h = canvas.height, n = count;
    remember(video, now, w, h, Math.max(0.2, n * delay), whole);
    const past = k => at(now - k * delay);
    ctx.globalAlpha = 1;
    if (style === 'tunnel') {
      cover(ctx, video, video.videoWidth, video.videoHeight, w, h, whole);
      const step = Math.pow(0.1, 1 / n), sx = Math.sin(now * 0.31) * 0.16 * w, sy = Math.sin(now * 0.23 + 1) * 0.12 * h;
      for (let k = 1; k <= n; k++) {
        const s = Math.pow(step, k), x = (w - w * s) / 2 + sx * (1 - s), y = (h - h * s) / 2 + sy * (1 - s);
        ctx.fillStyle = 'rgba(22,15,12,.55)';     // a soft edge, so each frame reads as further away
        const e = Math.max(1, 5 * s * w / 1000);
        ctx.fillRect(x - e, y - e, w * s + 2 * e, h * s + 2 * e);
        ctx.drawImage(past(k), x, y, w * s, h * s);
      }
    } else if (style === 'trails') {
      ctx.drawImage(past(n), 0, 0, w, h);
      for (let k = n - 1; k >= 1; k--) {
        const s = 1 + k * 0.012;
        ctx.globalAlpha = 1 / (n - k + 1);          // every past moment weighs the same
        ctx.drawImage(past(k), (w - w * s) / 2, (h - h * s) / 2, w * s, h * s);
      }
      ctx.globalAlpha = 0.45;
      cover(ctx, video, video.videoWidth, video.videoHeight, w, h, false);
      ctx.globalAlpha = 1;
    } else if (style === 'ripple') {
      const far = Math.hypot(w, h) / 2;
      ctx.drawImage(past(n - 1), 0, 0, w, h);
      for (let k = n - 2; k >= 0; k--) {
        ctx.save(); ctx.beginPath(); ctx.arc(w / 2, h / 2, far * (k + 1) / n, 0, 7); ctx.clip();
        ctx.drawImage(past(k), 0, 0, w, h); ctx.restore();
      }
    } else {                                        // strips, newest in the middle
      const all = 2 * n - 1;
      for (let i = 0; i < all; i++) {
        const c = past(Math.abs(i - n + 1)), a = Math.round(i * w / all), b = Math.round((i + 1) * w / all), q = c.width / w;
        ctx.drawImage(c, a * q, 0, (b - a) * q, c.height, a, 0, b - a, h);
      }
    }
  }
  return { draw, reset };
})();
