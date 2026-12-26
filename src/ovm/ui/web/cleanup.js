// Clean up screen: find copies, compare them side by side, recycle the extras.
Screens.cleanup = (() => {
  const root = $('#cleanup');
  let folders = [], groups = [], keep = new Map(), on = new Set(), scanned = false, job = null;
  const deep = h('input', { type: 'checkbox', checked: true }), other = h('input', { type: 'checkbox' }), where = h('div.row.wrap'), out = h('div'), note = h('div.note');
  const scan = btn('▶ Look for duplicates', guard(async () => {
    if (job) { job.cancel(); return; }
    scan.textContent = 'Stop';
    const text = h('div', {}, 'Starting'), bar = h('i'), wrap = h('div.bar.busy', {}, bar);
    out.replaceChildren(h('div.card', {}, text, wrap)); groups = []; foot();
    try {
      job = OVM.job('folder.scan', { folders, recursive: deep.checked, deep: other.checked }, j => { text.textContent = j.text; wrap.classList.toggle('busy', j.percent == null); bar.style.width = j.percent == null ? '' : j.percent + '%'; });
      const r = await job.done; scanned = true; groups = r.groups; keep = new Map(groups.map(g => [g.id, g.keep])); on = new Set(groups.filter(g => g.kind === 'identical').map(g => g.id)); draw(r.broken || [], r.note);
    } catch (e) { out.replaceChildren(); start(); throw e; }
    finally { job = null; scan.textContent = scanned ? 'Look again' : '▶ Look for duplicates'; foot(); }
  }), 'go');
  const KIND = { identical: ['Identical copies', 'green'], same_video: ['Same video, different file', 'amber'], maybe: ['Might be the same', 'dim'] };
  const victims = () => groups.filter(g => on.has(g.id)).flatMap(g => g.files.filter(f => f.path !== keep.get(g.id)));
  const stamp = f => ({ path: f.path, size: f.size, mtime: f.mtime, key: f.key });
  // Take files out of the results; a group needs a kept file and a copy.
  function drop(gone) {
    const before = groups.length;
    groups = groups.map(g => ({ ...g, files: g.files.filter(f => !gone.has(f.path)) })).filter(g => g.files.length > 1);
    // Never pick a new file to keep without the person seeing it.
    for (const g of groups) if (!g.files.some(f => f.path === keep.get(g.id))) { keep.set(g.id, g.files[0].path); on.delete(g.id); }
    if (!before) return;
    bad = bad.filter(b => !gone.has(b.path));
    if (groups.length) draw(bad); else if (bad.length) { draw(bad); } else { out.replaceChildren(h('div.empty', {}, h('b', {}, 'Nothing left to clean up'), 'Look again to check the folders as they are now.')); foot(); }
  }
  const remove = btn('', guard(async () => {
    const v = victims();
    if (!await confirmBox('Move the extra copies to the Recycle Bin?', `${plural(v.length, 'file')}, ${size(v.reduce((a, f) => a + f.size, 0))}. The ones marked Keep stay. You can get the others back from the Recycle Bin.`, 'Move to Recycle Bin', 'bad')) return;
    const act = groups.filter(g => on.has(g.id)).map(g => ({ kind: g.kind, keep: stamp(g.files.find(f => f.path === keep.get(g.id))), extras: g.files.filter(f => f.path !== keep.get(g.id)).map(stamp) }));
    const r = await track('Moving copies to the Recycle Bin', cb => OVM.job('folder.recycle_copies', { groups: act }, cb)).done, failed = new Set(r.failed.map(f => f.path));
    if (failed.size) toast(`${plural(failed.size, 'file')} could not be moved. ${r.failed[0].message}`, 'bad', 9000); else toast(`${plural(v.length, 'file')} moved to the Recycle Bin.`, 'ok');
    drop(new Set(v.map(f => f.path).filter(p => !failed.has(p)))); fresh();
  }), 'bad');

  // Files were renamed, moved or replaced since the search: take them out.
  let timer = null;
  async function fresh() {
    timer = null;
    if (!groups.length || job) return;
    const files = groups.flatMap(g => g.files.map(stamp));
    try { const gone = new Set(await OVM.call('folder.changed_files', { files })); if (gone.size) drop(gone); } catch (e) { console.error(e); }
  }
  OVM.on('folder.changed', () => { if (!timer && groups.length) timer = setTimeout(fresh, 700); });

  let bad = [];           // broken files from the last search
  function draw(broken, note) {
    bad = broken;
    if (!groups.length) out.replaceChildren(h('div.empty', {}, h('b', {}, 'No duplicates'), other.checked ? 'Every video in these folders is different.' : 'No two files are exactly the same. To find the same video in another quality, tick the slower search above.'));
    else out.replaceChildren(...groups.map(card));
    if (note) out.prepend(h('div.card.amber', {}, note));
    if (broken.length) out.append(h('div.card', {}, h('h2', {}, `${plural(broken.length, 'broken or unfinished file')}`), ...broken.map(b => h('div.row', { style: 'padding:4px 0' }, h('span.cut.grow', { title: b.path }, base(b.path)), h('span.dim', {}, b.why), btn('Show file', guard(() => OVM.call('shell.reveal', { path: b.path })), 'q s')))));
    foot();
  }
  function card(g) {
    const [name, color] = KIND[g.kind] || KIND.maybe, best = Math.max(...g.files.map(f => f.height || 0));
    const el = h('div.card');
    const render = () => {
      const tick = h('input', { type: 'checkbox', checked: on.has(g.id), onchange: () => { tick.checked ? on.add(g.id) : on.delete(g.id); foot(); } });
      el.replaceChildren(h('div.row.wrap', {}, h('label.c', {}, tick, h('b.' + color, {}, name)), h('span.dim.grow', {}, g.why || ''),
        btn('Compare', () => Screens.multiplay.play({ folders: [], paths: g.files.slice(0, 4).map(f => f.path), mode: 'compare' }), 'q s'),
        btn('Not duplicates', guard(async () => { await OVM.call('folder.not_duplicates', { paths: g.files.map(f => f.path) }); groups = groups.filter(x => x !== g); el.remove(); foot(); }), 'q s')),
      h('div.pair', {}, ...g.files.map(f => {
        const k = keep.get(g.id) === f.path, shot = h('div.shot'); if (f.kind === 'video') shot.style.backgroundImage = `url("${OVM.url('thumb/?path=' + encodeURIComponent(f.path)).replace(/[()'"]/g, c => '%' + c.charCodeAt(0).toString(16))}")`;
        return h('label.copy' + (k ? '.keep' : ''), {}, shot, h('div.row', {}, h('input', { type: 'radio', name: 'k' + g.id, checked: k, onchange: () => { keep.set(g.id, f.path); render(); foot(); } }), h('b.' + (k ? 'green' : 'dim'), {}, k ? 'Keep' : 'Extra copy')),
          h('div', { style: 'word-break:break-word;margin:4px 0' }, f.name), h('div.dim.small', {}, [f.height && `${f.width}×${f.height}`, clock(f.duration), size(f.size)].filter(Boolean).join(' · '), f.height && f.height === best && g.files.some(x => (x.height || 0) < best) && h('span.best', {}, ' sharpest')), h('div.dim.small.cut', { title: f.folder }, f.folder));
      })));
    };
    render(); return el;
  }
  function foot() {
    const v = victims(), bytes = v.reduce((a, f) => a + f.size, 0);
    remove.hidden = !groups.length; remove.disabled = !v.length; remove.textContent = `Recycle ${plural(v.length, 'extra copy', 'extra copies')}`;
    note.textContent = v.length ? `Frees ${size(bytes)}` : groups.length ? 'Tick the groups to clean up' : '';
  }
  function start() { if (!out.firstChild) out.append(h('div.empty', {}, h('b', {}, 'Find copies you don\'t need'), 'Files of the same size are compared byte by byte. The slower search also looks at the pictures, to find the same video in another quality.')); }
  function places() {
    where.replaceChildren(...folders.map(f => h('span.b.q', { style: 'cursor:default' }, f, folders.length > 1 && h('button.x', { title: 'Leave out', onclick: () => { folders = folders.filter(x => x !== f); places(); } }, '✕'))),
      btn('Add a folder', guard(async () => { const p = await OVM.call('shell.pick_folder'); if (p && !folders.includes(p)) { folders.push(p); places(); } }), 'q'), h('label.c', {}, deep, 'Subfolders'), h('label.c', { title: 'Also lists broken files. With thousands of videos this can take many minutes. You can stop it and carry on later.' }, other, 'Also look for other qualities (slower)'));
  }
  root.append(h('div.pad', {}, h('h1', {}, 'Clean up'), where, out), h('div.foot', {}, scan, remove, note));
  return { init() { folders = [State.workdir]; places(); start(); foot(); }, show() { fresh(); }, folder() { if (!groups.length && folders.length < 2) { folders = [State.workdir]; places(); } } };
})();
