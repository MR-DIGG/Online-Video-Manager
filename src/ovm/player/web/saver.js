// What a hidden pause shows: a slow tide of small blocks in the app's colors.
// It covers the whole page, so nothing of the wall can be seen behind it.
const Saver = (() => {
  const box = document.getElementById('saver'), canvas = box.querySelector('canvas');
  const COLORS = ['#3a2517', '#6b4c34', '#ff7847', '#ffb454', '#ff3d81'], STEP = 26;
  let on = false, last = 0;
  function paint(t) {
    const w = innerWidth, h = innerHeight, ctx = canvas.getContext('2d', { alpha: false });
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    ctx.globalAlpha = 1; ctx.fillStyle = '#160f0c'; ctx.fillRect(0, 0, w, h);
    for (let y = 0, r = 0; y < h; y += STEP, r++) for (let x = 0, c = 0; x < w; x += STEP, c++) {
      const v = Math.sin(c * 0.21 + t * 0.5) + Math.sin(r * 0.27 - t * 0.37) + Math.sin((c + r) * 0.13 + t * 0.29) + Math.sin(Math.hypot(c - 22, r - 12) * 0.31 - t * 0.6);
      const a = (v + 4) / 8;                                   // 0 to 1
      if (a < 0.42) continue;
      const s = (STEP - 6) * Math.min(1, (a - 0.42) * 2.4);
      ctx.globalAlpha = 0.25 + 0.55 * a;
      ctx.fillStyle = COLORS[Math.min(4, Math.floor((a - 0.42) / 0.58 * 5.5))];
      ctx.fillRect(x + (STEP - s) / 2, y + (STEP - s) / 2, s, s);
    }
  }
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  function frame(ms) {
    if (!on) return;
    requestAnimationFrame(frame);
    if (ms - last < 40 || (still.matches && last)) return;
    last = ms; paint(ms / 1000);
  }
  return {
    show(yes) {
      if (yes === on) return;
      on = yes; last = 0;
      if (on) paint(performance.now() / 1000);                 // before it is seen: never a gap
      box.hidden = !on;
      if (on) requestAnimationFrame(frame);
    },
    get on() { return on; },
  };
})();
