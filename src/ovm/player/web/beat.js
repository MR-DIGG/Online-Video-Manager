// Finds the beats in a piece of music. Works on plain numbers (one channel of
// samples), so it can be tested without a browser.
//   1. how suddenly the sound gets louder, 100 times a second, per band
//   2. the tempo at which those jumps repeat best
//   3. the chain of beats that fits both (dynamic programming, after Ellis 2007)
(root => {
  const RATE = 100;                        // onset values per second

  function fft(re, im) {
    const n = re.length;
    for (let i = 1, j = 0; i < n; i++) {
      let bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; }
    }
    for (let len = 2; len <= n; len <<= 1) {
      const ang = -2 * Math.PI / len, half = len >> 1;
      for (let k = 0; k < half; k++) {
        const wr = Math.cos(ang * k), wi = Math.sin(ang * k);
        for (let i = k; i < n; i += len) {
          const j = i + half, xr = re[j] * wr - im[j] * wi, xi = re[j] * wi + im[j] * wr;
          re[j] = re[i] - xr; im[j] = im[i] - xi; re[i] += xr; im[i] += xi;
        }
      }
    }
  }

  function onsets(x, sr) {
    const N = 512, hop = sr / RATE, frames = Math.max(0, Math.floor((x.length - N) / hop));
    const edges = [1, 4, 8, 16, 32, 64, 128, 256], bands = edges.length - 1;
    const win = Float32Array.from({ length: N }, (_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / N));
    const out = new Float32Array(frames), re = new Float32Array(N), im = new Float32Array(N);
    let last = new Float32Array(bands);
    for (let f = 0; f < frames; f++) {
      const at = Math.floor(f * hop);
      for (let i = 0; i < N; i++) { re[i] = x[at + i] * win[i]; im[i] = 0; }
      fft(re, im);
      const now = new Float32Array(bands);
      let jump = 0;
      for (let b = 0; b < bands; b++) {
        let e = 0;
        for (let k = edges[b]; k < edges[b + 1]; k++) e += re[k] * re[k] + im[k] * im[k];
        now[b] = Math.log(1 + 100 * e / (edges[b + 1] - edges[b]));
        if (f) jump += Math.max(0, now[b] - last[b]) * (b < 2 ? 2 : 1);     // drums and bass count double
      }
      out[f] = jump;
      last = now;
    }
    // remove the local average, so loud passages don't drown the quiet ones
    const flat = new Float32Array(frames), half = RATE / 2;
    let sum = 0, a = 0, b = 0;
    for (let f = 0; f < frames; f++) {
      while (b < Math.min(frames, f + half)) sum += out[b++];
      while (a < f - half) sum -= out[a++];
      flat[f] = Math.max(0, out[f] - sum / (b - a));
    }
    return flat;
  }

  function tempo(o) {
    let best = 0, period = RATE / 2;
    const score = lag => {
      let s = 0;
      const lo = Math.floor(lag), t = lag - lo;
      for (let i = lo + 1; i < o.length; i++) s += o[i] * (o[i - lo] * (1 - t) + o[i - lo - 1] * t);
      return s / (o.length - lo);
    };
    for (let bpm = 60; bpm <= 200; bpm += 0.5) {
      const lag = 60 * RATE / bpm, prior = Math.exp(-0.5 * (Math.log2(bpm / 120) / 0.9) ** 2);
      const s = (score(lag) + 0.5 * score(2 * lag)) * prior;
      if (s > best) { best = s; period = lag; }
    }
    return { period, strength: best };
  }

  function detect(x, sr) {
    const o = onsets(x, sr);
    let peak = 0;
    for (const v of o) peak = Math.max(peak, v);
    if (o.length < 3 * RATE || peak < 1e-3) return { bpm: 0, beats: [] };
    const { period, strength } = tempo(o);
    if (!strength) return { bpm: 0, beats: [] };
    let mean = 0;
    for (const v of o) mean += v * v;
    const norm = Math.sqrt(mean / o.length) || 1;
    const score = new Float32Array(o.length), from = new Int32Array(o.length).fill(-1);
    const near = Math.round(period / 2), farthest = Math.round(period * 2), tight = 100;
    for (let i = 0; i < o.length; i++) {
      let best = 0, back = -1;
      for (let lag = near; lag <= farthest && lag <= i; lag++) {
        const s = score[i - lag] - tight * Math.log(lag / period) ** 2;
        if (s > best) { best = s; back = i - lag; }
      }
      score[i] = o[i] / norm + best;
      from[i] = back;
    }
    let end = o.length - 1;
    for (let i = Math.max(0, o.length - farthest); i < o.length; i++) if (score[i] > score[end]) end = i;
    const beats = [], lead = 256 / sr;                    // a frame describes its middle
    for (let i = end; i >= 0; i = from[i]) beats.push(i / RATE + lead);
    beats.reverse();
    return { bpm: Math.round(60 * RATE / period * 2) / 2, beats };
  }

  const api = { detect };
  if (typeof module !== 'undefined') module.exports = api; else root.Beat = api;
})(globalThis);
