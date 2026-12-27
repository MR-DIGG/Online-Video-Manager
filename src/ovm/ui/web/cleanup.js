// Clean up screen: find copies, then look at every file marked for removal
// next to the one it matches, and recycle the ones that may go.
Screens.cleanup = (() => {
  const root = $('#cleanup');
  let folders = [], groups = [], keep = new Map(), on = new Set(), stay = new Set(), bad = [], scanned = false, job = null, since = null, looked = 0;
  const deep = h('input', { type: 'checkbox', checked: true }), other = h('input', { type: 'checkbox' }), where = h('div.row.wrap'), out = h('div'), note = h('div.note');
  const what = h('select', { title: 'Look for copies of', onchange: () => foot() }, ...[['', 'Copies of every file'], ['landed', 'Copies of what just landed'], ['24', 'Copies of what came in the last 24 hours'], ['168', 'Copies of what came in the last 7 days']].map(([v, t]) => h('option', { value: v }, t)));
  const scan = btn('▶ Look for duplicates', guard(async () => {
    if (job) { job.cancel(); return; }
    scan.textContent = 'Stop'; since = what.value;
    const text = h('div', {}, 'Starting'), bar = h('i'), wrap = h('div.bar.busy', {}, bar);
    out.replaceChildren(h('div.card', {}, text, wrap)); remember(); groups = []; foot();
    try {
      job = OVM.job('folder.scan', { folders, recursive: deep.checked, deep: other.checked, since: +since || since || null }, j => { text.textContent = j.text; wrap.classList.toggle('busy', j.percent == null); bar.style.width = j.percent == null ? '' : j.percent + '%'; });
      const r = await job.done; scanned = true; bad = r.broken || []; looked = r.looked; groups = []; keep = new Map(); on = new Set(); stay = new Set(); add(r.groups); draw(r.note);
    } catch (e) { out.replaceChildren(); start(); throw e; }
    finally { job = null; scan.textContent = scanned ? 'Look again' : '▶ Look for duplicates'; foot(); marked(); }
  }), 'go');
  const KIND = { identical: ['Identical copies', 'green'], same_video: ['Same video, different file', 'amber'], maybe: ['Might be the same', 'dim'] };
  const extras = g => g.files.filter(f => f.path !== keep.get(g.id));
  // Everything marked for removal, and what was marked but stays after all.
  const pairs = () => groups.filter(g => on.has(g.id)).flatMap(g => extras(g).map(f => ({ g, f, kept: g.files.find(x => x.path === keep.get(g.id)) })));
  const victims = () => pairs().map(p => p.f).filter(f => !stay.has(f.path));
  const stamp = f => ({ path: f.path, size: f.size, mtime: f.mtime, key: f.key });
  const facts = f => [f.height && `${f.width}×${f.height}`, clock(f.duration), size(f.size)].filter(Boolean).join(' · ');
  const news = f => f.landed && h('span.magenta.small', {}, 'Just landed');
  const thumb = f => f.kind === 'video' && 'thumb/?path=' + encodeURIComponent(f.path);
  // What was decided by hand, by the file's key: that survives a rename and a new search.
  const chosen = new Map();
  function remember(only) {
    for (const g of groups) if (!only || g.files.some(f => only.has(f.path))) for (const f of g.files) {
      const k = keep.get(g.id) === f.path;
      if (k && f.path !== g.keep) chosen.set(f.key, 'keep'); else if (!k && stay.has(f.path)) chosen.set(f.key, 'stay'); else chosen.delete(f.key);
    }
  }
  function recall(g, files) {
    for (const f of files) {
      if (chosen.get(f.key) === 'keep') keep.set(g.id, f.path);
      if (chosen.get(f.key) === 'stay') stay.add(f.path);
    }
    stay.delete(keep.get(g.id));
  }
  function add(more) { for (const g of more) { groups.push(g); keep.set(g.id, g.keep); if (g.kind === 'identical') on.add(g.id); recall(g, g.files); } }

  // Downloads that turned out to have the bytes of an older file. They are
  // listed without a search, and nothing happens to them until it's asked for.
  let asking = false;
  async function marked() {
    if (job || asking) return;
    asking = true;
    try {
      const list = await OVM.call('folder.marked'), have = new Set(groups.flatMap(g => g.files.map(f => f.path)));
      $('#navCopies').textContent = list.reduce((a, g) => a + g.files.length - 1, 0) || '';
      // More copies of the same file join its group.
      const fresh = list.filter(g => g.files.slice(1).some(f => !have.has(f.path)));
      if (job || !fresh.length) return;
      for (const g of fresh) {
        const old = groups.find(x => x.kind === 'identical' && x.files.some(f => f.key === g.files[0].key)), more = g.files.filter(f => !have.has(f.path));
        if (old) { old.files.push(...more); recall(old, more); } else add([g]);
      }
      draw();
    } catch (e) { console.error(e); } finally { asking = false; }
  }
  // Take files out of the results; a group needs a kept file and a copy.
  function drop(gone) {
    const before = groups.length; remember(gone);
    groups = groups.map(g => ({ ...g, files: g.files.filter(f => !gone.has(f.path)) })).filter(g => g.files.length > 1);
    // Never pick a new file to keep without the person seeing it.
    for (const g of groups) if (!g.files.some(f => f.path === keep.get(g.id))) { keep.set(g.id, g.files[0].path); on.delete(g.id); }
    if (!before) return;
    bad = bad.filter(b => !gone.has(b.path));
    if (groups.length || bad.length) draw(); else { leave(); out.replaceChildren(h('div.empty', {}, h('b', {}, 'Nothing left to clean up'), 'Look again to check the folders as they are now.')); foot(); }
  }

  // ------------------------------------------------ what is marked for removal
  let open = false, at = null, sides = [];
  const review = h('div', { hidden: true, tabIndex: 0 }), stage = h('div.stage'), list = h('div'), rows = new Map(), results = h('div', {}, where, out);
  const play = btn('Pause', () => { const go = sides.some(v => v.paused); for (const v of sides) go ? v.play().catch(() => {}) : v.pause(); }, 'q s');
  const seek = h('input.grow', { type: 'range', min: 0, max: 1000, value: 0, 'aria-label': 'Position', oninput: () => { for (const v of sides) if (v.duration) v.currentTime = Math.min(v.duration - .1, longest() * seek.value / 1000); } });
  const sound = h('select', { title: 'Sound', onchange: () => listen() }, ...[['', 'No sound'], ['0', 'Sound: left'], ['1', 'Sound: right']].map(([v, t]) => h('option', { value: v }, t)));
  const longest = () => Math.max(0, ...sides.map(v => v.duration || 0));
  const listen = () => { for (const v of sides) v.muted = sound.value === '' || v.dataset.side !== sound.value; };
  // Windows won't recycle a file that is still open for playing.
  const release = () => { for (const v of sides) { v.pause(); v.removeAttribute('src'); v.load(); } sides = []; };
  function side(f, n) {
    const box = h('div.shot'), v = f.kind !== 'other' && f.media && h('video', { muted: true, loop: true, playsInline: true, preload: 'auto' });
    const none = () => { sides = sides.filter(x => x !== v); const pic = picture(thumb(f)); pic.append(h('span.dim.small', {}, 'It can\'t be played here')); box.replaceChildren(pic); controls(); };
    if (v) {
      v.dataset.side = n; box.append(v); sides.push(v); v.onerror = () => { if (v.getAttribute('src')) none(); };
      v.addEventListener('loadedmetadata', () => { if (f.kind === 'video' && !v.videoWidth) none(); });
      v.addEventListener('timeupdate', () => {
        if (v !== sides[0]) return;
        if (document.activeElement !== seek || !v.paused) seek.value = 1000 * v.currentTime / (longest() || 1);
        const w = sides[1]; if (w && !v.paused && w.duration > v.currentTime && !w.seeking && Math.abs(w.currentTime - v.currentTime) > .3) w.currentTime = v.currentTime;
      });
      v.addEventListener('play', controls); v.addEventListener('pause', controls);
      v.src = OVM.url(f.media);
    }
    return box;
  }
  const controls = () => { play.textContent = sides.some(v => !v.paused) ? 'Pause' : 'Play'; play.disabled = seek.disabled = sound.disabled = !sides.length; };
  function show(p) {
    release(); at = p ? p.f.path : null;
    if (!p) { stage.replaceChildren(); return; }
    const all = pairs(), n = all.findIndex(x => x.f.path === at), goes = !stay.has(at);
    const card = (f, i, title, color, cls) => h('div.copy' + cls, {}, side(f, i), h('div.row', {}, h('b.' + color + '.grow.cut', {}, title), btn('Show file', guard(() => OVM.call('shell.reveal', { path: f.path })), 'q s')),
      h('div.cut', { title: f.path }, news(f), f.landed && ' ', f.name), h('div.dim.small.cut', { title: f.folder }, [facts(f), f.folder].join(' · ')));
    stage.replaceChildren(h('div.row', {}, h('span.grow.cut', {}, `${n + 1} of ${all.length.toLocaleString()} `, h('span.dim', {}, p.g.why || '')),
      btn('▲', () => step(-1), 'q s', { title: 'Previous (arrow up)', disabled: !n }), btn('▼', () => step(1), 'q s', { title: 'Next (arrow down)', disabled: n === all.length - 1 })),
    h('div.pair', {}, card(p.kept, 0, 'Keep', 'green', '.keep'), goes ? card(p.f, 1, 'Marked for removal', 'red', '.goes') : card(p.f, 1, 'Stays too', 'green', '.keep')),
    h('div.row.wrap', { style: 'margin-top:9px' }, play, seek, sound, btn(goes ? 'Keep both' : 'Mark it again', () => spare(p), 'q s', { title: 'Key: K' }), btn('Keep the marked one', () => swap(p), 'q s', { title: 'Key: S' })));
    listen(); for (const v of sides) v.play().catch(() => {}); controls();
    for (const [k, el] of rows) el.classList.toggle('sel', k === at);
  }
  function step(d) { const all = pairs(), n = all.findIndex(x => x.f.path === at) + d; if (!all[n]) return; show(all[n]); const el = rows.get(at); if (el) el.scrollIntoView({ block: 'nearest' }); }
  function spare(p) { stay.has(p.f.path) ? stay.delete(p.f.path) : stay.add(p.f.path); fill(); if (p.f.path === at) show(p); }
  function swap(p) { keep.set(p.g.id, p.f.path); stay.delete(p.f.path); stay.delete(p.kept.path); fill(); show(pairs().find(x => x.f.path === p.kept.path)); }
  function line(p) {
    const goes = !stay.has(p.f.path);
    const tick = h('input', { type: 'checkbox', checked: goes, title: 'Marked for removal', onclick: e => e.stopPropagation(), onchange: () => spare(p) });
    const el = h('div.found.gone' + (p.f.path === at ? '.sel' : ''), { onclick: () => { if (at !== p.f.path) show(p); review.focus({ preventScroll: true }); } }, tick, picture(thumb(p.f)),
      h('div', { style: 'min-width:0' }, h('div.cut' + (goes ? '.red' : ''), { title: p.f.path }, p.f.name), h('div.dim.small.cut', {}, facts(p.f), ' ', news(p.f))),
      picture(thumb(p.kept)), h('div', { style: 'min-width:0' }, h('div.cut.green', { title: p.kept.path }, p.kept.name), h('div.dim.small.cut', {}, facts(p.kept))));
    el.dataset.is = [goes, p.kept.path]; return el;
  }
  function fill() {
    const all = pairs(), now = new Set(all.map(p => p.f.path)), first = list.firstChild || h('div.found.gone.dim.small', {}, h('span'), h('span'), h('span', {}, 'Marked for removal'), h('span'), h('span', {}, 'Stays'));
    for (const k of [...rows.keys()]) if (!now.has(k)) rows.delete(k);
    // Lists of thousands: only make new rows for what changed.
    for (const p of all) { const el = rows.get(p.f.path); if (!el || el.dataset.is !== String([!stay.has(p.f.path), p.kept.path])) rows.set(p.f.path, line(p)); }
    arrange(list, [first, ...all.map(p => rows.get(p.f.path))]); foot();
  }
  function enter() { open = true; results.hidden = true; review.hidden = false; fill(); show(pairs()[0]); root.firstChild.scrollTop = 0; review.focus({ preventScroll: true }); foot(); }
  function leave() { open = false; release(); at = null; stage.replaceChildren(); rows.clear(); list.replaceChildren(); review.hidden = true; results.hidden = false; }
  review.addEventListener('keydown', e => {
    if (e.target.matches('input[type=range],select,button')) return;
    const p = pairs().find(x => x.f.path === at), act = { ArrowUp: () => step(-1), ArrowDown: () => step(1), ' ': () => play.click(), k: () => p && spare(p), s: () => p && swap(p) }[e.key];
    if (act && !e.ctrlKey && !e.metaKey) { e.preventDefault(); act(); }
  });
  review.append(stage, h('div.card', {}, list));

  const back = btn('Back to the groups', () => { leave(); draw(); }, 'q');
  const remove = btn('', guard(async () => {
    if (!open) { enter(); return; }
    const v = victims();
    // Only these: more copies can land while the question is open.
    const ok = new Set(v), act = pairs().reduce((m, p) => { if (ok.has(p.f)) { if (!m.has(p.g)) m.set(p.g, { kind: p.g.kind, keep: stamp(p.kept), extras: [] }); m.get(p.g).extras.push(stamp(p.f)); } return m; }, new Map());
    if (!await confirmBox('Move the marked files to the Recycle Bin?', `${plural(v.length, 'file')}, ${size(v.reduce((a, f) => a + f.size, 0))}. You can get them back from the Recycle Bin.`, 'Move to Recycle Bin', 'bad')) return;
    show(null); await new Promise(r => setTimeout(r, 300));
    const r = await track('Moving copies to the Recycle Bin', cb => OVM.job('folder.recycle_copies', { groups: [...act.values()] }, cb)).done, failed = new Set(r.failed.map(f => f.path));
    if (failed.size) toast(`${plural(failed.size, 'file')} could not be moved. ${r.failed[0].message}`, 'bad', 9000); else toast(`${plural(v.length, 'file')} moved to the Recycle Bin.`, 'ok');
    drop(new Set(v.map(f => f.path).filter(p => !failed.has(p)))); fresh();
  }), 'bad');

  // Files were renamed, moved or replaced since the search: take them out.
  let timer = null;
  async function fresh() {
    timer = null;
    if (job) return;
    const files = groups.flatMap(g => g.files.map(stamp));
    if (files.length) try { const gone = new Set(await OVM.call('folder.changed_files', { files })); if (gone.size) drop(gone); } catch (e) { console.error(e); }
    await marked();
  }
  const soon = () => { if (!timer && (groups.length || $('#navCopies').textContent)) timer = setTimeout(fresh, 700); };
  OVM.on('folder.changed', soon);
  let soonMarked = null; OVM.on('folder.marked', () => { if (!soonMarked) soonMarked = setTimeout(() => { soonMarked = null; marked(); }, 1500); });
  OVM.on('connected', () => marked());

  // ------------------------------------------------------------- the groups
  function draw(text) {
    if (open) {                     // stay with the pair that is being looked at
      const all = pairs();
      if (all.length) { fill(); if (!all.some(p => p.f.path === at && rows.has(at))) show(all[0]); return; }
      leave();
    }
    const some = since && !looked;
    if (!groups.length) out.replaceChildren(h('div.empty', {}, h('b', {}, some ? 'Nothing new' : 'No duplicates'), some ? (since === 'landed' ? 'Nothing has landed in these folders since you opened the app.' : 'No files came into these folders in that time.') : since ? `You have no other copy of the ${plural(looked, 'file')} that came in.` + (other.checked ? '' : ' To find the same video in another quality, tick the slower search above.') : other.checked ? 'Every video in these folders is different.' : 'No two files are exactly the same. To find the same video in another quality, tick the slower search above.'));
    else out.replaceChildren(...groups.map(card));
    if (text) out.prepend(h('div.card.amber', {}, text));
    if (bad.length) out.append(h('div.card', {}, h('h2', {}, `${plural(bad.length, 'broken or unfinished file')}`), ...bad.map(b => h('div.row', { style: 'padding:4px 0' }, h('span.cut.grow', { title: b.path }, base(b.path)), h('span.dim', {}, b.why), btn('Show file', guard(() => OVM.call('shell.reveal', { path: b.path })), 'q s')))));
    foot();
  }
  function card(g) {
    const [name, color] = KIND[g.kind] || KIND.maybe, best = Math.max(...g.files.map(f => f.height || 0));
    const el = h('div.card.group');
    const render = () => {
      const tick = h('input', { type: 'checkbox', checked: on.has(g.id), onchange: () => { tick.checked ? on.add(g.id) : on.delete(g.id); foot(); } });
      el.replaceChildren(h('div.row.wrap', {}, h('label.c', {}, tick, h('b.' + color, {}, name)), h('span.dim.grow', {}, g.why || ''),
        btn('Compare', () => Screens.multiplay.play({ folders: [], paths: g.files.slice(0, 4).map(f => f.path), mode: 'compare' }), 'q s'),
        btn('Not duplicates', guard(async () => { await OVM.call('folder.not_duplicates', { paths: g.files.map(f => f.path) }); groups = groups.filter(x => x !== g); el.remove(); foot(); marked(); }), 'q s')),
      h('div.pair', {}, ...g.files.map(f => {
        const k = keep.get(g.id) === f.path, too = !k && stay.has(f.path);
        return h('label.copy' + (k ? '.keep' : ''), {}, h('div.shot', {}, picture(thumb(f))), h('div.row', {}, h('input', { type: 'radio', name: 'k' + g.id, checked: k, onchange: () => { keep.set(g.id, f.path); stay.delete(f.path); render(); foot(); } }), h('b.' + (k || too ? 'green' : 'dim'), {}, k ? 'Keep' : too ? 'Stays too' : 'Extra copy'), news(f)),
          h('div', { style: 'word-break:break-word;margin:4px 0' }, f.name), h('div.dim.small', {}, facts(f), f.height && f.height === best && g.files.some(x => (x.height || 0) < best) && h('span.best', {}, ' sharpest')), h('div.dim.small.cut', { title: f.folder }, f.folder));
      })));
    };
    render(); return el;
  }
  function foot() {
    const v = victims(), bytes = v.reduce((a, f) => a + f.size, 0);
    scan.hidden = open; back.hidden = !open;
    remove.hidden = !groups.length; remove.disabled = open ? !v.length : !pairs().length;
    remove.textContent = open ? `Recycle ${plural(v.length, 'marked file')}` : `Check ${plural(v.length, 'marked file')}`;
    note.textContent = v.length ? `Frees ${size(bytes)}` : open ? 'Everything stays' : groups.length ? 'Tick the groups to clean up' : '';
  }
  function start() { if (!out.firstChild) out.append(h('div.empty', {}, h('b', {}, 'Find copies you don\'t need'), 'Files of the same size are compared byte by byte. The slower search also looks at the pictures, to find the same video in another quality.')); }
  function places() {
    where.replaceChildren(...folders.map(f => h('span.b.q', { style: 'cursor:default' }, f, folders.length > 1 && h('button.x', { title: 'Leave out', onclick: () => { folders = folders.filter(x => x !== f); places(); } }, '✕'))),
      btn('Add a folder', guard(async () => { const p = await OVM.call('shell.pick_folder'); if (p && !folders.includes(p)) { folders.push(p); places(); } }), 'q'), h('label.c', {}, deep, 'Subfolders'), what, h('label.c', { title: 'Also lists broken files. With thousands of videos this can take many minutes. You can stop it and carry on later.' }, other, 'Also look for other qualities (slower)'));
  }
  root.append(h('div.pad', {}, h('h1', {}, 'Clean up'), results, review), h('div.foot', {}, scan, back, remove, note));
  return { init() { folders = [State.workdir]; places(); start(); foot(); }, show() { fresh(); const p = open && pairs().find(x => x.f.path === at); if (p) show(p); }, hide() { release(); }, folder() { if (!groups.length && folders.length < 2) { folders = [State.workdir]; places(); } } };
})();
