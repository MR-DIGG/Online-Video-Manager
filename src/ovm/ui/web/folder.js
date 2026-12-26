// Folder screen: browse by picture, pick videos, and rename, move or edit them.
Screens.folder = (() => {
  const root = $('#folder');
  let data = { files: [], dirs: [], path: '', parent: null }, view = [], sel = new Set(), looked = 0, last = null, seq = 0, extra = null, loaded = false, dirty = true;
  const els = new Map();

  const path = h('input.grow', { type: 'text', spellcheck: false, 'aria-label': 'Folder', onkeydown: e => { if (e.key === 'Enter') setFolder(path.value.trim()); } });
  const find = h('input', { type: 'text', placeholder: 'Search names', oninput: () => draw() });
  const sort = h('select', { title: 'Sort by', onchange: () => draw() }, ...[['name', 'Name'], ['new', 'Newest first'], ['old', 'Oldest first'], ['long', 'Longest first'], ['short', 'Shortest first'], ['big', 'Largest first'], ['res', 'Best resolution first']].map(([v, t]) => h('option', { value: v }, t)));
  const kind = h('select', { title: 'Show', onchange: () => draw() }, ...[['media', 'Video and sound'], ['video', 'Video only'], ['all', 'All files']].map(([v, t]) => h('option', { value: v }, t)));
  const deep = h('input', { type: 'checkbox', onchange: () => load() });
  let rows = false, state = 'any';
  // Where a file stands. The folder part works it out; nothing is saved.
  const STATUS = { landed: ['Just landed', 'magenta'], new: ['New', 'green'], rename: ['Needs renaming', 'amber'], unfinished: ['Unfinished', 'red'] };
  const states = h('div.tabs', { hidden: true, style: 'margin-top:9px;flex-wrap:wrap' });
  const has = (f, s) => s === 'any' || (s === 'sorted' ? !(f.status || []).some(x => x !== 'new') : (f.status || []).includes(s));
  const labels = f => h('span.marks', {}, ...(f.status || []).filter(s => STATUS[s]).map(s => h('span.' + STATUS[s][1], {}, STATUS[s][0])));
  const grid = h('div.grid', { tabIndex: 0 }), dirs = h('div.row.wrap', { style: 'margin-top:11px' }), note = h('div.note');
  const toggle = btn('List', () => { rows = !rows; grid.classList.toggle('rows', rows); toggle.textContent = rows ? 'Pictures' : 'List'; }, 'q');

  const names = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  const by = { name: (a, b) => names.compare(a.name, b.name), new: (a, b) => b.mtime - a.mtime, old: (a, b) => a.mtime - b.mtime, long: (a, b) => (b.duration || 0) - (a.duration || 0), short: (a, b) => (a.duration ?? 1e9) - (b.duration ?? 1e9), big: (a, b) => b.size - a.size, res: (a, b) => (b.height || 0) - (a.height || 0) };

  async function load() {
    const my = ++seq; dirty = false; looked = Date.now();
    try {
      const d = await OVM.call('folder.list', { path: State.workdir, recursive: deep.checked });
      if (my !== seq) return;
      // Files that didn't change stay the same objects, and keep their tiles.
      const old = new Map(data.files.map(f => [f.path, f]));
      d.files = d.files.map(f => { const o = old.get(f.path); return o && o.size === f.size && o.mtime === f.mtime ? Object.assign(o, { media: f.media, status: f.status }) : f; });
      data = d; loaded = true;
      const have = new Set(d.files.map(f => f.path)); sel = new Set([...sel].filter(p => have.has(p)));
      path.value = d.path; draw();
      // Lengths that need a slower look (avi, ts, flv) arrive as folder.details
      if (extra) extra.cancel();
      const slow = d.files.filter(f => f.duration == null && f.kind !== 'other' && !f.problem).map(f => f.path);
      extra = slow.length ? OVM.job('folder.details', { paths: slow }) : null;
      if (extra) extra.done.catch(() => {});
    } catch (e) { if (my === seq) { data = { files: [], dirs: [], path: State.workdir, parent: null }; draw(); oops(e); } }
  }
  function draw() {
    const q = find.value.trim().toLowerCase();
    const shown = data.files.filter(f => (kind.value === 'all' || (kind.value === 'video' ? f.kind === 'video' : f.kind !== 'other')) && (!q || f.name.toLowerCase().includes(q)));
    const count = s => shown.filter(f => has(f, s)).length;
    const some = Object.keys(STATUS).filter(s => s === state || count(s));
    if (!some.length) state = 'any';
    states.hidden = !some.length;
    states.replaceChildren(...[['any', 'All'], ...some.map(s => [s, STATUS[s][0]]), ['sorted', 'Sorted in']].map(([s, t]) => btn(`${t} ${count(s)}`, () => { state = s; draw(); }, 'q s' + (s === state ? ' on' : ''))));
    view = shown.filter(f => has(f, state)).sort(by[sort.value]);
    dirs.replaceChildren(...(data.parent ? [btn('▲ Up', () => setFolder(data.parent), 'q s')] : []), ...data.dirs.map(d => btn('▸ ' + d.name, () => setFolder(d.path), 'q s')));
    const now = new Set(view); for (const [p, el] of [...els]) if (!now.has(el.file)) els.delete(p);
    arrange(grid, view.map(f => els.get(f.path) || tile(f)));
    for (const f of view) els.get(f.path).classList.toggle('sel', sel.has(f.path));
    for (const f of view) { const el = els.get(f.path), now = String(f.status || ''); if (el.dataset.status !== now) { $('.marks', el).replaceWith(labels(f)); el.dataset.status = now; } }
    if (!view.length && loaded) grid.replaceChildren(h('div.empty', { style: 'grid-column:1/-1' }, h('b', {}, q || state !== 'any' ? 'No matches' : 'No videos here'), q ? 'Try another search.' : state !== 'any' ? 'Choose All to see every file.' : 'Pick another folder, or tick Subfolders.'));
    foot();
  }
  function tile(f) {
    const shot = h('div.shot', {}, f.kind === 'audio' ? '♪' : f.kind === 'video' ? '▶' : '▤');
    if (f.kind === 'video') shot.append(h('img', { loading: 'lazy', alt: '', src: OVM.url('thumb/?path=' + encodeURIComponent(f.path)), onerror: e => e.target.remove() }));
    const len = h('span.len', { hidden: f.duration == null }, clock(f.duration)); shot.append(len);
    const info = () => [size(f.size), f.height && f.height + 'p', rows && clock(f.duration)].filter(Boolean).join(' · ');
    const el = h('div.f' + (sel.has(f.path) ? '.sel' : ''), { title: f.path }, shot, labels(f), h('div.n', {}, f.name), h('div.dim.small', {}, info()));
    let timer, v;
    const off = () => { clearTimeout(timer); if (v) { v.pause(); v.removeAttribute('src'); v.load(); v.remove(); v = null; } };
    if (f.kind === 'video' && f.media) {
      shot.addEventListener('pointerenter', () => { timer = setTimeout(() => {
        v = h('video', { muted: true, playsInline: true, loop: true, src: OVM.url(f.media), onerror: off });
        v.addEventListener('loadedmetadata', () => { if (v && v.duration > 10) v.currentTime = v.duration * .2; }); shot.append(v); v.play().catch(() => {});
      }, 450); });
      shot.addEventListener('pointerleave', off);
    }
    el.addEventListener('click', e => pick(f, e)); el.addEventListener('dblclick', guard(() => OVM.call('shell.open_path', { path: f.path })));
    el.file = f; el.dataset.status = String(f.status || ''); els.set(f.path, el); return el;
  }
  function pick(f, e) {
    grid.focus({ preventScroll: true });
    if (e.shiftKey && last) {
      const a = view.findIndex(x => x.path === last), b = view.indexOf(f);
      if (a >= 0) { if (!e.ctrlKey) sel.clear(); view.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(x => sel.add(x.path)); }
    } else {
      if (e.ctrlKey || e.metaKey) sel.has(f.path) ? sel.delete(f.path) : sel.add(f.path);
      else { const only = sel.size === 1 && sel.has(f.path); sel.clear(); if (!only) sel.add(f.path); }
      last = f.path;
    }
    marks();
  }
  const marks = () => { for (const [p, el] of els) el.classList.toggle('sel', sel.has(p)); foot(); };
  grid.addEventListener('keydown', e => {
    if (e.key === 'a' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); view.forEach(f => sel.add(f.path)); marks(); }
    if (e.key === 'Escape') { sel.clear(); marks(); }
    if (e.key === 'Delete' && sel.size) recycle();
    if (e.key === 'F2') rename();
  });

  const chosen = () => view.filter(f => sel.has(f.path));
  const result = (r, did) => { const ok = Array.isArray(r.done) ? r.done.length : r.done; if (ok) toast(`${plural(ok, 'file')} ${did}.`, 'ok'); if (r.failed.length) toast(`${plural(r.failed.length, 'file')} could not be ${did}. ${r.failed[0].message}`, 'bad', 9000); };
  const recycle = guard(async () => {
    const c = chosen(); if (!c.length) return;
    if (!await confirmBox('Move to the Recycle Bin?', `${plural(c.length, 'file')}, ${size(c.reduce((a, f) => a + f.size, 0))}. You can get them back from the Recycle Bin.`, 'Move to Recycle Bin', 'bad')) return;
    result(await OVM.call('folder.recycle', { paths: c.map(f => f.path) }), 'moved to the Recycle Bin'); sel.clear(); load();
  });
  const move = guard(async () => {
    const c = chosen(), to = await OVM.call('shell.pick_folder', { start: State.workdir }); if (!to) return;
    result(await track('Moving files', cb => OVM.job('folder.move', { paths: c.map(f => f.path), to }, cb)).done, 'moved'); sel.clear(); load();
  });

  const rename = guard(async () => {
    const files = (sel.size ? chosen() : view).filter(f => f.kind !== 'other'); if (!files.length) return;
    // Carry on in the folder's own style, if it has one.
    const s = State.info.settings, own = data.pattern, out = h('div', { style: 'max-height:38vh;overflow:auto;margin-top:12px' });
    const t = h('input', { type: 'text', value: (own && own.template) || s.rename_template || 'Summer Vacation #[number]', style: 'width:100%' });
    const start = h('input', { type: 'number', value: own ? '' : s.rename_start ?? (s.rename_template ? '' : 1), min: 0, placeholder: own && own.next != null ? String(own.next) : 'next', title: 'Leave empty to carry on from the highest number in the folder', style: 'width:80px' }), pad = h('input', { type: 'number', value: (own ? own.pad : s.rename_pad) ?? 0, min: 0, max: 8, style: 'width:80px' });
    const order = h('select', {}, h('option', { value: 'name' }, 'Name'), h('option', { value: 'date' }, 'Date')); order.value = s.rename_order || 'name';
    let plan = [], n = 0, timer;
    const preview = async () => {
      const my = ++n;
      try {
        const p = await OVM.call('folder.rename_preview', { paths: files.map(f => f.path), template: t.value, start: start.value === '' ? null : +start.value, pad: +pad.value || 0, order: order.value });
        if (my !== n) return; plan = p;
        out.replaceChildren(h('table', {}, h('tr', {}, h('th', {}, 'Now'), h('th', {}, 'New name')), ...p.slice(0, 300).map(x => h('tr', {}, h('td.dim', {}, x.old), h('td', {}, x.new, x.problem && h('div.red.small', {}, x.problem))))), ...(p.length > 300 ? [h('p.dim', {}, `and ${p.length - 300} more`)] : []));
      } catch (e) { if (my === n) { plan = []; out.replaceChildren(h('p.red', {}, e.message)); } }
    };
    [t, start, pad, order].forEach(x => x.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(preview, 200); }));
    const piece = x => btn(x, () => { t.setRangeText(`[${x}]`, t.selectionStart, t.selectionEnd, 'end'); t.focus(); preview(); }, 'q s');
    dialog(`Rename ${plural(files.length, 'file')}`, [t, h('div.row.wrap', { style: 'margin:8px 0' }, h('span.dim', {}, 'Add:'), ...['number', 'name', 'date', 'length', 'resolution'].map(piece)),
      h('div.row.wrap', {}, h('label.c', {}, 'Start at', start), h('label.c', {}, 'Digits', pad), h('label.c', {}, 'Order by', order)), out],
    [['Rename', async () => {
      await preview();
      if (!plan.length) return false;
      if (plan.some(x => x.problem)) { toast('Fix the names marked in red first.', 'bad'); return false; }
      const r = await OVM.call('folder.rename', { items: plan.map(x => ({ path: x.path, new: x.new })) });
      const values = { rename_template: t.value, rename_start: start.value === '' ? null : +start.value, rename_pad: +pad.value || 0, rename_order: order.value };
      State.info.settings = await OVM.call('shell.set', { values });
      result(r, 'renamed'); sel.clear(); load();
    }, 'go']]);
    preview();
  });
  const undo = btn('Undo rename', guard(async () => { result(await OVM.call('folder.undo_rename'), 'renamed back'); load(); }), 'q', { hidden: true });

  function edit(action) {
    const c = chosen().filter(f => f.kind !== 'other'), one = c[0]; if (!one) return;
    const run = (title, options) => track(title, cb => OVM.job('folder.edit', { action, paths: c.map(f => f.path), options }, cb)).done.then(r => { if (r.paths.length) toast(`Made ${r.paths.length === 1 ? base(r.paths[0]) : plural(r.paths.length, 'new file')}.`, 'ok', 7000); if (r.failed.length) toast(`${plural(r.failed.length, 'file')} didn't work. ${r.failed[0].message}`, 'bad', 9000); load(); }, oops);
    const pickOne = (label, values) => { const s = h('select', {}, ...values.map(([v, t]) => h('option', { value: v }, t))); return [s, h('label.c', {}, label, s)]; };
    const keep = h('p.dim', {}, 'This makes a new file. The original stays as it is.');
    if (action === 'trim') {
      const a = h('input', { type: 'text', value: '0:00' }), b = h('input', { type: 'text', value: clock(one.duration) });
      const v = one.media && h('video', { src: OVM.url(one.media), controls: true, style: 'width:100%;max-height:42vh;background:#000' });
      const quick = h('input', { type: 'checkbox' });
      const now = x => btn('Use this moment', () => { if (v) x.value = clock(v.currentTime); }, 'q s');
      dialog('Trim ' + one.name, [v, h('div.row.wrap', { style: 'margin-top:10px' }, h('label.c', {}, 'From', a), now(a), h('label.c', {}, 'To', b), now(b)), h('p', {}, h('label.c', {}, quick, 'Instant cut with no quality loss (may start slightly early)')), keep], [['Trim', () => {
        const start = seconds(a.value), end = seconds(b.value);
        if (Number.isNaN(start) || Number.isNaN(end) || (end != null && end <= (start || 0))) { toast('Check the times. They look like 1:30, and the end comes after the start.', 'bad'); return false; }
        run('Trimming', { start: start || 0, end, exact: !quick.checked });
      }, 'go']]);
    } else if (action === 'join') {
      const order = [...c], list = h('div'); const redraw = () => list.replaceChildren(...order.map((f, i) => h('div.row', { style: 'padding:3px 0' }, h('span.grow.cut', {}, `${i + 1}. ${f.name}`), btn('▲', () => { if (i) { order.splice(i - 1, 0, order.splice(i, 1)[0]); redraw(); } }, 'q s', { disabled: !i, title: 'Move up' })))); redraw();
      dialog(`Join ${plural(c.length, 'video')}`, [list, keep], [['Join', () => { c.splice(0, c.length, ...order); run('Joining', {}); }, 'go']]);
    } else {
      const set = { convert: ['Convert', 'Convert to', [['mp4', 'mp4, plays almost anywhere'], ['mkv', 'mkv'], ['webm', 'webm']], 'format'], shrink: ['Shrink', 'Make it', [[1080, '1080p'], [720, '720p'], [480, '480p']], 'height'], extract_audio: ['Get the sound', 'Save as', [['mp3', 'mp3'], ['m4a', 'm4a'], ['opus', 'opus']], 'format'] }[action];
      const [s, el] = pickOne(set[1], set[2]); if (action === 'shrink') s.value = 720;
      dialog(`${set[0]}: ${plural(c.length, 'file')}`, [el, keep], [[set[0], () => { run(set[0], { [set[3]]: action === 'shrink' ? +s.value : s.value }); }, 'go']]);
    }
  }
  const editBox = h('select', { title: 'Edit', onchange: () => { const a = editBox.value; editBox.value = ''; edit(a); } }, ...[['', 'Edit…'], ['trim', 'Trim'], ['join', 'Join together'], ['convert', 'Convert'], ['shrink', 'Shrink'], ['extract_audio', 'Get the sound']].map(([v, t]) => h('option', { value: v }, t)));
  const play = btn('▶ Play in Multiplay', () => { const c = chosen(); Screens.multiplay.play(c.length ? { paths: c.map(f => f.path), folders: [] } : { paths: [], folders: [State.workdir] }); }, 'go');
  const ren = btn('Rename', rename, 'q'), mov = btn('Move', move, 'q'), del = btn('Recycle', recycle, 'bad');
  function foot() {
    const c = chosen(), n = c.length;
    play.textContent = n ? `▶ Play ${n} in Multiplay` : '▶ Play folder in Multiplay'; play.disabled = !view.some(f => f.kind === 'video');
    ren.textContent = n ? 'Rename' : 'Rename all'; ren.disabled = !view.length; mov.disabled = del.disabled = editBox.disabled = !n;
    editBox.options[1].disabled = n !== 1; editBox.options[2].disabled = n < 2;
    note.textContent = n ? `${n} selected, ${size(c.reduce((a, f) => a + f.size, 0))}` : `${plural(view.length, 'file')}, ${size(view.reduce((a, f) => a + f.size, 0))}`;
    if (loaded) OVM.call('folder.can_undo').then(u => { undo.hidden = !u; }, () => {});
  }

  root.append(h('div.pad', {}, h('h1', {}, 'Folder'), h('div.row', {}, path, btn('Browse', guard(() => chooseFolder())), btn('Open in Windows', guard(() => OVM.call('shell.open_path', { path: State.workdir })), 'q')),
    h('div.row.wrap', { style: 'margin-top:9px' }, find, sort, kind, h('label.c', {}, deep, 'Subfolders'), toggle, btn('Refresh', () => load(), 'q')), states, dirs, grid),
  h('div.foot', {}, play, ren, undo, mov, editBox, del, note));

  OVM.on('folder.details', list => { const m = new Map(data.files.map(f => [f.path, f])); for (const d of list) { const f = m.get(d.path); if (f) { Object.assign(f, d); const el = els.get(f.path); if (el) { const len = $('.len', el); len.textContent = clock(f.duration); len.hidden = f.duration == null; el.lastChild.textContent = [size(f.size), f.height && f.height + 'p'].filter(Boolean).join(' · '); } } } });
  let later = null;
  OVM.on('folder.changed', () => { 
    // During a big download this comes with every file: look again now and then.
    dirty = true; if (later) return;
    later = setTimeout(() => { later = null; if (dirty && root.classList.contains('on')) load(); }, Math.max(400, looked + 4000 - Date.now()));
  });
  OVM.on('downloads.item', i => { if (i.state === 'done') dirty = true; });
  return { init() {}, only(s) { state = s; find.value = ''; dirty = true; go('folder'); }, show() { if (dirty) load(); }, folder() { sel.clear(); state = 'any'; dirty = true; if (root.classList.contains('on')) load(); } };
})();
