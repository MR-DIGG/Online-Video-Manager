// Small helpers for the main window's screens.
const $ = (sel, root = document) => root.querySelector(sel);

// h('div.card', {onclick}, 'text', child...) — text is always set as text, so
// titles from websites and file names can't inject markup.
function h(tag, props, ...kids) {
  const [name, ...classes] = tag.split('.');
  const el = document.createElement(name || 'div');
  if (classes.length) el.className = classes.join(' ');
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'style') el.style.cssText = v;
    else if (k in el && k !== 'list') el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}
const btn = (text, onclick, cls = '', props = {}) => h('button.b' + (cls && '.' + cls.replace(/ /g, '.')), { type: 'button', onclick, ...props }, text);
// A small picture. It is only fetched once it scrolls into view.
const picture = url => h('div.pic', {}, /^(https?:|thumb\/)/.test(url || '') && h('img', { loading: 'lazy', decoding: 'async', alt: '', draggable: false, referrerPolicy: 'no-referrer', src: url.startsWith('thumb/') ? OVM.url(url) : url, onerror: e => e.target.remove() }));

// Make box hold exactly these elements in this order, touching only what
// changed, so that lists of thousands stay smooth and keep their place.
function arrange(box, els) {
  const want = new Set(els);
  for (const el of [...box.children]) if (!want.has(el)) el.remove();
  let at = box.firstChild;
  for (const el of els) { if (el === at) at = at.nextSibling; else box.insertBefore(el, at); }
}

const plural = (n, one, many = one + 's') => `${n.toLocaleString()} ${n === 1 ? one : many}`;
function size(n) {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (n >= 1024 && i < 4) { n /= 1024; i++; }
  return (n < 10 && i ? n.toFixed(1) : Math.round(n)) + ' ' + u[i];
}
function clock(s) {
  if (s == null) return '';
  s = Math.round(s); const p = n => String(n).padStart(2, '0');
  return s >= 3600 ? `${Math.floor(s / 3600)}:${p(Math.floor(s / 60) % 60)}:${p(s % 60)}` : `${Math.floor(s / 60)}:${p(s % 60)}`;
}
// "1:30", "1:02:03" or "90" -> seconds; '' -> null; anything else -> NaN
function seconds(t) {
  t = t.trim(); if (!t) return null;
  if (!/^\d+(:\d{1,2}){0,2}(\.\d+)?$/.test(t)) return NaN;
  return t.split(':').reduce((a, x) => a * 60 + +x, 0);
}
const base = p => p.replace(/[\\/]+$/, '').split(/[\\/]/).pop() || p;

function toast(text, kind = '', ms = 5000, action) {
  const t = h('div.toast' + (kind && '.' + kind), {}, text, ' ');
  if (action) t.append(btn(action[0], () => { t.remove(); action[1](); }, 's'));
  t.append(h('button.x', { title: 'Close', onclick: () => t.remove() }, '✕'));
  $('#toasts').append(t); while ($('#toasts').children.length > 3) $('#toasts').firstChild.remove();
  if (ms) setTimeout(() => t.remove(), ms);
}
function oops(e) {
  if (e.code === 'cancelled') return;
  console.error(e);
  toast(e.message || String(e), 'bad', 9000, e.detail ? ['Details', () => dialog('What went wrong', [h('p', {}, e.message), h('pre', { style: 'white-space:pre-wrap;user-select:text' }, e.detail)], [])] : null);
}
// Wraps a click handler: shows errors, and ignores more clicks while it runs.
function guard(fn) {
  let busy = false;
  return async (...a) => { if (busy) return; busy = true; try { await fn(...a); } catch (e) { oops(e); } finally { busy = false; } };
}

// dialog('Title', [content], [['Do it', fn, 'go']]) -> the element. fn may
// return false to keep it open.
function dialog(title, body, actions, cancel = 'Cancel') {
  const d = h('dialog', { onclose: () => d.remove() }, h('h1', {}, title), ...body);
  const foot = h('div.foot', {}, btn(actions.length ? cancel : 'Close', () => d.close(), 'q'));
  for (const [text, fn, cls] of actions) foot.append(btn(text, guard(async () => { if (await fn() !== false) d.close(); }), cls || ''));
  d.append(foot); document.body.append(d); d.showModal();
  return d;
}
const confirmBox = (title, text, yes, cls = 'go') => new Promise(res => {
  const d = dialog(title, [h('p', {}, text)], [[yes, () => { res(true); }, cls]]);
  d.addEventListener('close', () => res(false));
});

// Long jobs show in the corner of the menu, so other screens stay usable.
function track(title, job, onProgress) {
  const text = h('div.dim.cut', {}, 'Starting'), bar = h('i'), wrap = h('div.bar.busy', {}, bar);
  const el = h('div.task', {}, h('button.x', { title: 'Stop', onclick: () => t.cancel() }, '✕'), h('div.cut', {}, title), text, wrap);
  $('#tasks').append(el);
  const t = job(j => {
    text.textContent = text.title = j.text || ''; wrap.classList.toggle('busy', j.percent == null);
    bar.style.width = j.percent == null ? '' : j.percent + '%';
    onProgress && onProgress(j);
  });
  t.done.then(() => el.remove(), () => el.remove());
  return t;
}
const State = { info: null, workdir: '' };
const Screens = {};      // name -> {show(), hide()}
