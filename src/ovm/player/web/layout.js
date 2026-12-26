// Where tiles go. Pure arithmetic: a box is {x, y, w, h}, each a fraction (0-1)
// of the wall. Nothing here touches the page, so it can be tested on its own.
(root => {
  function random(seed) {                  // small repeatable generator (mulberry32)
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function grid(rows, cols) {
    const out = [];
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++)
      out.push({ x: c / cols, y: r / rows, w: 1 / cols, h: 1 / rows });
    return out;
  }

  // n boxes stacked in `cols` columns inside `area`; a short last row stretches.
  function stack(n, cols, area) {
    const rows = Math.ceil(n / cols), out = [];
    for (let i = 0; i < n; i++) {
      const r = Math.floor(i / cols), inRow = r === rows - 1 ? n - r * cols : cols, c = i - r * cols;
      out.push({ x: area.x + area.w * c / inRow, y: area.y + area.h * r / rows, w: area.w / inRow, h: area.h / rows });
    }
    return out;
  }

  // Mixed sizes with no gaps or overlap: keep cutting the biggest box in two,
  // across its long side, so no tile ends up as a sliver.
  function mosaic(n, aspect, seed) {
    const rnd = random(seed), cuts = [1 / 3, 0.4, 0.5, 0.5, 0.6, 2 / 3];
    const boxes = [{ x: 0, y: 0, w: 1, h: 1 }];
    while (boxes.length < n) {
      let k = 0;
      boxes.forEach((b, i) => { if (b.w * b.h > boxes[k].w * boxes[k].h + 1e-9) k = i; });
      const b = boxes.splice(k, 1)[0], f = cuts[Math.floor(rnd() * cuts.length)];
      const shape = b.w * aspect / b.h;
      if (shape > 0.95 + rnd() * 0.5)
        boxes.push({ ...b, w: b.w * f }, { ...b, x: b.x + b.w * f, w: b.w * (1 - f) });
      else
        boxes.push({ ...b, h: b.h * f }, { ...b, y: b.y + b.h * f, h: b.h * (1 - f) });
    }
    return boxes;
  }

  // Box 0 is the large one.
  function spotlight(n, side) {
    if (n < 1) return [{ x: 0, y: 0, w: 1, h: 1 }];
    if (side === 'middle' && n > 1) {
      const w = 0.64, m = (1 - w) / 2, left = Math.ceil(n / 2);
      return [{ x: m, y: 0, w, h: 1 },
              ...stack(left, 1, { x: 0, y: 0, w: m, h: 1 }),
              ...stack(n - left, 1, { x: m + w, y: 0, w: m, h: 1 })];
    }
    const cols = n <= 4 ? 1 : 2, w = cols === 1 ? 0.76 : 0.64;
    const right = side === 'right';
    return [{ x: right ? 1 - w : 0, y: 0, w, h: 1 },
            ...stack(n, cols, { x: right ? 0 : w, y: 0, w: 1 - w, h: 1 })];
  }

  // Slide the line a tile shares with its neighbours. Every tile touching the
  // same stretch of that line moves with it, so the wall stays filled.
  // axis: 'x' or 'y'; far: true for the right/bottom edge. Returns new boxes.
  function moveEdge(boxes, i, axis, far, to, min) {
    const [p, s, q, t] = axis === 'x' ? ['x', 'w', 'y', 'h'] : ['y', 'h', 'x', 'w'];
    const eps = 1e-4, line = boxes[i][p] + (far ? boxes[i][s] : 0);
    if (line < eps || line > 1 - eps) return boxes;          // the wall's own edge
    let lo = boxes[i][q], hi = lo + boxes[i][t];
    const before = new Set(), after = new Set();
    for (let grew = true; grew;) {
      grew = false;
      boxes.forEach((b, k) => {
        if (before.has(k) || after.has(k)) return;
        const ends = Math.abs(b[p] + b[s] - line) < eps, starts = Math.abs(b[p] - line) < eps;
        if (!ends && !starts) return;
        if (Math.min(hi, b[q] + b[t]) - Math.max(lo, b[q]) < eps) return;
        (ends ? before : after).add(k);
        lo = Math.min(lo, b[q]); hi = Math.max(hi, b[q] + b[t]);
        grew = true;
      });
    }
    let a = 0, z = 1;
    before.forEach(k => { a = Math.max(a, boxes[k][p] + min); });
    after.forEach(k => { z = Math.min(z, boxes[k][p] + boxes[k][s] - min); });
    if (a > z) return boxes;
    to = Math.max(a, Math.min(z, to));
    return boxes.map((b, k) => before.has(k) ? { ...b, [s]: to - b[p] }
      : after.has(k) ? { ...b, [p]: to, [s]: b[p] + b[s] - to } : b);
  }

  // Echo: how many steps behind each tile runs.
  function echoOrder(rows, cols, spread) {
    const n = rows * cols, idx = [...Array(n).keys()];
    if (spread !== 'middle') return idx;
    const d = i => Math.hypot(Math.floor(i / cols) - (rows - 1) / 2, i % cols - (cols - 1) / 2);
    const rings = [...new Set(idx.map(i => d(i).toFixed(3)))].sort((a, b) => a - b);
    return idx.map(i => rings.indexOf(d(i).toFixed(3)));
  }

  const api = { random, grid, mosaic, spotlight, moveEdge, echoOrder };
  if (typeof module !== 'undefined') module.exports = api; else root.Layout = api;
})(globalThis);
