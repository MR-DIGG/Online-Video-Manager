// Download screen: look up links, choose what to get, and run the queue.
Screens.download = (() => {
  const root = $('#download');
  let items = [], checking = false, downloading = false, presets = [], look = null;

  const box = h('textarea.grow', { placeholder: 'Paste one or more links, or type to search', rows: 1, spellcheck: false, 'aria-label': 'Links or search',
    onkeydown: e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); go(false); } } });
  const preset = h('select', { title: 'Quality', onchange: () => OVM.call('shell.set', { values: { preset: preset.value } }).catch(oops) });
  const more = h('div.card', { hidden: true });
  const found = h('div'), queue = h('div'), news = h('div'), note = h('div.note');
  // Each button does what it says and nothing else. While it's going on, the same place holds its stop.
  const call = (name, args) => guard(() => OVM.call('downloads.' + name, args && args()));
  const checkBtn = btn('', call('check')), checkStop = btn('Stop checking', call('stop_check'), 'q');
  const getBtn = btn('', call('download'), 'go'), getStop = btn('Stop downloading', call('stop_download'), 'q');
  const blindBtn = btn('', call('download', () => ({ unchecked: true })), 'q', { title: 'Download the videos that are not checked. Some may be videos you already have.' });
  const landedBtn = btn('', () => Screens.folder.only('landed'), 'q', { hidden: true, title: 'Show the finished downloads in the Folder screen' });
  const failedBtn = btn('', call('retry', () => ({ ids: items.filter(i => i.state === 'failed').map(i => i.id) })), 'q');

  const f = {
    start: h('input', { type: 'text', placeholder: 'start, like 1:30' }), end: h('input', { type: 'text', placeholder: 'end, like 2:45' }),
    subs: h('input', { type: 'text', placeholder: 'like en, es' }),
    rate: h('input', { type: 'text', placeholder: 'no limit' }),
    chapters: h('input', { type: 'checkbox' }), sponsors: h('input', { type: 'checkbox' }), live: h('input', { type: 'checkbox' }),
    thumb: h('input', { type: 'checkbox' }), own: h('input', { type: 'checkbox' }),
    sign: h('select', {}, h('option', { value: '' }, 'Off'), h('option', { value: 'firefox' }, 'My Firefox sign-in'), h('option', { value: 'file' }, 'A sign-in file…')),
  };
  let cookies = null;
  f.sign.onchange = guard(async () => {
    if (f.sign.value !== 'file') { cookies = null; return; }
    const p = await OVM.call('shell.pick_files', { types: ['Sign-in file (*.txt)'] }).catch(e => { f.sign.value = ''; throw e; });
    if (p.length) cookies = p[0]; else f.sign.value = '';
  });
  const field = (t, ...els) => h('label', {}, h('span', {}, t), ...els);
  const tick = (el, t) => h('label.c', {}, el, t);
  more.append(h('div.opts', { style: 'margin:0' },
    h('div', {}, h('div.dim', { style: 'margin-bottom:3px' }, 'Only part of the video'), h('div.row', {}, f.start, f.end)),
    field('Subtitles', f.subs), field('Speed limit in MB per second', f.rate), field('Sign-in for private videos', f.sign),
    tick(f.own, 'Folder for each channel or playlist'), tick(f.chapters, 'One file per chapter'), tick(f.sponsors, 'Skip sponsor parts (YouTube)'),
    tick(f.live, 'Live streams from the beginning'), tick(f.thumb, 'Put the thumbnail in the file')));
  const save = (el, key, get) => el.addEventListener('change', () => OVM.call('shell.set', { values: { [key]: get() } }).catch(oops));
  save(f.own, 'own_folder', () => f.own.checked); save(f.thumb, 'embed_thumb', () => f.thumb.checked);
  save(f.rate, 'limit_rate', () => rate());
  const rate = () => { const n = parseFloat(f.rate.value); return n > 0 ? Math.round(n * 1048576) : null; };

  function options() {
    const start = seconds(f.start.value), end = seconds(f.end.value);
    if (Number.isNaN(start) || Number.isNaN(end) || (start != null && end != null && end <= start))
      throw new Error('Check the start and end times. They look like 1:30, and the end comes after the start.');
    return { folder: State.workdir, preset: preset.value, format_id: null, start, end,
      subtitles: f.subs.value.split(/[\s,]+/).filter(Boolean), split_chapters: f.chapters.checked, skip_sponsors: f.sponsors.checked,
      live_from_start: f.live.checked, sign_in: f.sign.value === 'file' ? cookies : f.sign.value || null,
      own_folder: f.own.checked, limit_rate: rate(), embed_thumb: f.thumb.checked };
  }

  const go = guard(async now => {
    const text = box.value.trim();
    if (!text) { box.focus(); return; }
    const opts = options();
    const links = text.match(/https?:\/\/\S+/g);
    if (!links) return search(text);
    box.value = '';
    try {
      if (links.length > 1) { for (const url of [...new Set(links)]) await one(url, opts, now, true); }
      else await one(links[0], opts, now, false);
    } catch (e) { if (!box.value) box.value = text; throw e; }
  });

  async function one(url, opts, now, many) {
    const r = await lookup('Reading the link', cb => OVM.job('downloads.look', { url, folder: opts.folder, sign_in: opts.sign_in }, cb), e => broken(e, url, opts, now));
    if (!r) return;
    const fresh = r.entries.filter(wanted), single = r.entries.length === 1, open = !single && n(r, 'check');
    // Several videos that aren't checked yet: "Download now" lets the person say what to do with them.
    if (!many && ((single && !fresh.length) || (now && open) || (!single && State.info.settings.show_list_first))) { show(r, opts, true); return; }
    // Among several links: what is certainly new downloads, the rest waits in the queue and says so.
    const sure = fresh.filter(e => e.state !== 'check'), rest = fresh.filter(e => e.state === 'check');
    if (now && open) { if (sure.length) await add(sure, opts, 'download'); await add(rest, opts); }
    else if (fresh.length) await add(fresh, opts, now && 'download');
    if (single) toast(now ? 'Downloading.' : 'Added to the queue.', 'ok', 2500);
    else if (many) toast(`${r.title}: ${counts(r)}`, 'ok');
    else { r.started = now; show(r, opts, false); }
  }
  const search = async query => {
    const opts = options();
    const r = await lookup('Searching', cb => OVM.job('downloads.search', { query, limit: 25, folder: opts.folder }, cb));
    if (r) show(r, opts, true, true);
  };
  async function lookup(title, job, failed) {
    if (look) look.cancel();
    found.replaceChildren(h('div.card', {}, h('div.row', {}, h('div.grow', {}, title + '…'), btn('Cancel', () => t.cancel(), 'q s')), h('div.bar.busy', {}, h('i'))));
    let error;
    const t = look = job(j => { const d = $('.grow', found); if (d && j.text) d.textContent = j.text; });
    try { return await t.done; } catch (e) { if (e.code === 'cancelled') return null; if (!failed || !e.action) throw e; error = e; }
    finally { if (look === t) { look = null; found.replaceChildren(); } }
    failed(error); return null;
  }
  // then: "check" or "download" what was added. Without it nothing starts.
  async function add(entries, opts, then) {
    const added = await OVM.call('downloads.add', { entries, options: opts });
    if (then) await OVM.call('downloads.' + then, { ids: added.map(i => i.id) });
  }

  // A link that couldn't be read, with the same ways out as a failed download.
  function broken(e, url, opts, now) {
    const again = extra => { found.replaceChildren(); return one(url, { ...opts, ...extra }, now, false); };
    found.replaceChildren(h('div.card', {}, h('div.row', {}, h('div.grow', { style: 'min-width:0' }, h('div.red', {}, e.message), h('div.dim.small.cut', {}, url)),
      ...ways(e, url, again, () => found.replaceChildren()), h('button.x', { title: 'Close', onclick: () => found.replaceChildren() }, '✕')),
      e.detail && h('details', {}, h('summary', {}, 'Details'), h('pre', {}, e.detail))));
  }
  function ways(error, url, again, done = () => {}) {
    const a = error && error.action, out = [];
    if (a === 'sign_in') out.push(btn('Use my sign-in', guard(async () => {
      if (!f.sign.value) { const ok = await confirmBox('Use your Firefox sign-in?', 'The app reads the sign-in from Firefox while it is open and does not save it. Chrome does not allow this. For Chrome, choose a sign-in file under Options.', 'Use Firefox'); if (!ok) return; f.sign.value = 'firefox'; }
      await again({ sign_in: options().sign_in });
    }), 's'));
    if (a === 'update_tools') out.push(btn('Update tools', () => Screens.settings.update(), 's'));
    if (a === 'open_page') out.push(btn('Find it on the page', guard(async () => {
      await track('Watching the page', cb => OVM.job('downloads.catch', { url }, cb)).done;
      done();
      toast('Found the video. It is in the queue.', 'ok');
    }), 's'));
    out.push(btn('Retry', guard(() => again()), 'q s'));
    return out;
  }

  // The real qualities of one video, with sizes.
  const exact = guard(async () => {
    const links = box.value.match(/https?:\/\/\S+/g) || [], opts = options();
    if (links.length !== 1) throw new Error('Paste the link of one video first.');
    const url = links[0];
    const r = await lookup('Reading the qualities', cb => OVM.job('downloads.formats', { url, sign_in: opts.sign_in }, cb), e => broken(e, url, opts, false));
    if (!r) return;
    if (!r.formats.length) throw new Error('This site offers only one quality.');
    const pick = h('select', { size: Math.min(10, Math.max(3, r.formats.length)), style: 'width:100%' }, ...r.formats.map((x, i) => h('option', { value: x.id, selected: !i }, [x.label, x.ext, x.size && size(x.size)].filter(Boolean).join(' · '))));
    const subs = r.subtitles.map(s => h('label.c', {}, h('input', { type: 'checkbox', value: s.lang, checked: opts.subtitles.includes(s.lang) }), s.name));
    const get = now => async () => {
      const langs = subs.map(l => l.firstChild).filter(x => x.checked).map(x => x.value);
      const sound = (presets.find(p => p.id === opts.preset) || {}).kind === 'audio';
      await add([url], { ...opts, preset: sound ? presets.find(p => p.kind !== 'audio').id : opts.preset, format_id: pick.value, subtitles: subs.length ? langs : opts.subtitles }, now && 'download');
      if (box.value.trim() === url) box.value = '';
    };
    dialog('Choose the exact quality', [pick, subs.length && h('p', {}, 'Subtitles'), subs.length && h('div.subs', {}, ...subs)].filter(Boolean),
      [['Add to queue', get(false)], ['Download now', get(true), 'go']]);
  });

  // "check": the names settle nothing, only checking the videos themselves does.
  const wanted = e => e.state === 'new' || e.state === 'check';
  const n = (r, s) => r.entries.filter(e => e.state === s).length;
  // Reading a list only tells what isn't in the folder. "New" is said after a check, which also finds reposts.
  const counts = r => [`${n(r, 'new')} not here yet`, n(r, 'check') && `${n(r, 'check')} not checked`, `${n(r, 'have')} already here`, n(r, 'probably') && `${n(r, 'probably')} probably here`, r.gone && `${r.gone} private or deleted`].filter(Boolean).join(' · ');

  // The card for a playlist, a channel or search results. choose: nothing has
  // been queued yet, so the ticks and the buttons decide.
  function show(r, opts, choose, isSearch) {
    const picked = new Set(choose && !isSearch ? r.entries.filter(wanted) : []);
    let tab = isSearch ? 'all' : n(r, 'new') && choose ? 'new' : n(r, 'check') ? 'check' : n(r, 'probably') ? 'probably' : 'all';
    const list = h('div.list'), tabs = h('div.tabs');
    const act = (then, said) => guard(async () => {
      const chosen = r.entries.filter(e => picked.has(e));
      await add(chosen, opts, then); found.replaceChildren(); toast(said(plural(chosen.length, 'video')), 'ok', 3000);
    });
    const test = btn('', act('check', x => `Checking ${x}.`), 'go'), get = btn('', act('download', x => `Downloading ${x}.`));
    const put = btn('', act('', x => `${x} added to the queue.`), 'q'), acts = h('div.row.wrap', {}, test, get, put);
    const label = { new: ['Not here yet', 'green'], check: ['Not checked', 'magenta'], have: ['Already here', 'dim'], probably: ['Probably here', 'amber'] };
    const draw = () => {
      const all = picked.size.toLocaleString(), open = [...picked].some(e => e.state === 'check');
      test.textContent = `Check ${all}`; test.hidden = !open; get.classList.toggle('go', !open); get.disabled = put.disabled = !picked.size;
      get.textContent = !picked.size ? 'Nothing ticked' : open ? `Download ${all} without checking` : `Download ${all}`; put.textContent = `Add ${all} to queue`; put.hidden = !picked.size;
      tabs.replaceChildren(...[['all', 'All'], ['new', 'Not here yet'], ['check', 'Not checked'], ['probably', 'Probably here'], ['have', 'Already here']]
        .filter(([k]) => k === 'all' || n(r, k)).map(([k, t]) => btn(`${t} ${k === 'all' ? r.entries.length : n(r, k)}`, () => { tab = k; rows(); draw(); }, 'q s' + (k === tab ? ' on' : ''))),
        h('div.grow'), btn('Tick all shown', () => { shown().forEach(e => picked.add(e)); rows(); draw(); }, 'q s'), btn('Untick all', () => { picked.clear(); rows(); draw(); }, 'q s'));
    };
    const shown = () => r.entries.filter(e => tab === 'all' || e.state === tab);
    const rows = () => list.replaceChildren(...shown().map(e => h('label.found', {},
      h('input', { type: 'checkbox', checked: picked.has(e), onchange: ev => { ev.target.checked ? picked.add(e) : picked.delete(e); draw(); } }),
      picture(e.thumb), h('div.cut', { title: e.path ? `Matches ${e.path}` : e.title }, e.title || e.url, h('div.dim.small.cut', {}, e.path ? base(e.path) : e.uploader || '')),
      h('span.dim', {}, e.live ? 'Live' : clock(e.duration)), h('span.' + label[e.state][1], {}, label[e.state][0]))));
    const card = h('div.card', {}, h('div.row', {},
      h('div.grow', {}, h('b.amber.cut', {}, r.title || 'Results'), h('div', {}, isSearch ? plural(r.entries.length, 'result') : counts(r)),
        r.incomplete ? h('div.amber', { role: 'status' }, r.incomplete) : null,
        n(r, 'check') ? h('div.dim', {}, 'Checking looks for each video among your files and in the rest of the queue. It downloads nothing.') : null,
        !choose && h('div.dim', {}, r.entries.some(wanted) ? r.started ? 'What isn\'t here yet is downloading.' : 'They are in the queue. Nothing starts until you press a button below.' : 'Nothing new to download.')),
      h('button.x', { title: 'Close', onclick: () => found.replaceChildren() }, '✕')));
    if (r.entries.length) { card.append(h('div', { style: 'height:9px' }), acts, h('div', { style: 'height:9px' }), tabs, list); if (choose || n(r, 'probably')) rows(); draw(); }
    if (!choose && !n(r, 'probably')) { tabs.hidden = list.hidden = acts.hidden = true; card.firstChild.insertBefore(btn('See the list', e => { tabs.hidden = list.hidden = acts.hidden = false; rows(); e.target.remove(); }, 'q'), card.firstChild.lastChild); }
    found.replaceChildren(card);
  }

  // ---------------------------------------------------------------- queue
  const els = new Map();
  const STATE = { unchecked: 'Not checked', new: 'New', same: 'Same video', waiting: 'Waiting', running: 'Downloading', paused: 'Paused', done: 'Just landed', failed: 'Failed', unsure: "Couldn't check" };
  // Done without a download: the video was here, or is the same as another one in the queue.
  const skipped = i => /^(Already|Same)/.test(i.text || '');
  function row(i) {
    const bits = [i.percent != null && (i.state === 'running' || i.state === 'paused') && Math.round(i.percent) + '%', i.state === 'running' && i.speed && size(i.speed) + '/s', i.eta != null && i.state === 'running' && clock(i.eta) + ' left', i.state === 'done' && size(i.size)].filter(Boolean).join(' · ');
    const act = (t, name, cls = 'q s') => btn(t, guard(() => OVM.call('downloads.' + name, { ids: [i.id] })), cls);
    const acts = h('div.acts');
    if (i.state === 'running') acts.append(act('Pause', 'pause'));
    if (i.state === 'running' && i.can_finish) acts.append(act('Finish and keep', 'finish', 's'));
    if (i.state === 'paused') acts.append(act('Resume', 'resume'));
    if (i.state === 'failed') acts.append(...ways(i.error, i.url, async options => { await OVM.call('downloads.retry', { ids: [i.id], options }); }));
    if (i.state === 'unchecked') acts.append(act('Check', 'check'));
    if (i.state === 'unsure') acts.append(act('Check again', 'check'));
    if (['unchecked', 'new', 'same', 'unsure'].includes(i.state)) acts.append(act('Download', 'download'));
    if (i.probably && i.probably.length) acts.append(btn(`Look at ${i.probably.length} probably here`, () => { show({ title: i.title, entries: i.probably }, options(), false); $('.pad', root).scrollTop = 0; }, 'q s'));
    if (i.state === 'done' && i.path) acts.append(btn('Play', guard(() => OVM.call('shell.open_path', { path: i.path })), 'q s'), btn('Show file', guard(() => OVM.call('shell.reveal', { path: i.path })), 'q s'));
    acts.append(h('button.x', { title: 'Remove from the queue', onclick: guard(() => OVM.call('downloads.remove', { ids: [i.id] })) }, '✕'));
    const color = { running: 'amber', done: 'green', failed: 'red', unsure: 'amber', new: 'green', unchecked: 'magenta' }[i.state] || 'dim';
    const el = h('div.it', { draggable: ['unchecked', 'new', 'waiting', 'unsure'].includes(i.state) }, picture(i.thumb || (i.state === 'done' && i.path && 'thumb/?path=' + encodeURIComponent(i.path))),
      h('div', { style: 'min-width:0' }, h('div.cut', { title: i.url }, i.title || i.url),
        i.state === 'failed' && i.error ? h('div.red.small', {}, i.error.message, i.error.detail && h('details', {}, h('summary', {}, 'Details'), h('pre', {}, i.error.detail))) : (sub => sub && h('div.dim.small.cut', { title: sub }, sub))(i.text && i.text !== 'Done' ? i.text : i.group_title),
        i.state === 'running' && h('div.bar' + (i.percent == null ? '.busy' : ''), {}, h('i', i.percent == null ? {} : { style: `width:${i.percent}%` }))),
      h('div', {}, h('div.' + color, {}, i.state !== 'done' || (i.path && !skipped(i)) ? STATE[i.state] : i.path || skipped(i) ? 'Already here' : 'Done'), h('div.dim.small', {}, bits)), acts);
    el.dataset.id = i.id; el.dataset.state = i.state; el.dataset.thumb = i.thumb || (i.state === 'done' && i.path) || '';
    return el;
  }
  const same = (a, b) => a === b || JSON.stringify(a) === JSON.stringify(b);
  // A new row for an item, with the picture of the old one so it can't flicker.
  function renew(old, i) {
    const el = row(i), pic = old.firstChild;
    if (old.dataset.thumb === el.dataset.thumb) el.firstChild.replaceWith(pic);
    old.replaceWith(el); els.set(i.id, el);
  }
  // What the site says, and what the check found. For information: nothing waits for a click here.
  let notice = null, check = null, closed = {};
  function tell() {
    const c = check, num = x => (x || 0).toLocaleString();
    if (!notice || closed.notice !== notice) closed.notice = null;
    if (!c || c.running) closed.check = false;
    const close = key => h('button.x', { title: 'Close', onclick: () => { closed[key] = key === 'notice' ? notice : true; tell(); } }, '✕');
    news.replaceChildren(...[notice && !closed.notice && h('div.card.amber', { role: 'status' }, h('div.row', {}, h('div.grow', {}, notice),
        (checking || downloading) && btn('Try again now', () => OVM.call('downloads.try_now'), 's'), close('notice'))),
      c && !closed.check && h('div.card', {}, h('div.row', {}, h('b.grow', {}, c.running ? 'Checking' : c.done < c.total ? 'Checking stopped' : 'Checked'), !c.running && close('check')),
        h('div', {}, `Checked ${num(c.done)} of ${num(c.total)}: ` + [`${num(c.have)} already here`, c.same && `${num(c.same)} posted twice`, `${num(c.new)} new`, c.unknown && `${num(c.unknown)} couldn't be checked`, c.failed && `${num(c.failed)} failed`].filter(Boolean).join(', ')),
        c.running && c.text && h('div.dim', {}, c.text), c.note && h('div.amber', {}, c.note),
        c.how && h('div.dim.small', {}, c.how), c.running && h('div.bar', {}, h('i', { style: `width:${c.total ? 100 * c.done / c.total : 0}%` })))].filter(Boolean));
  }
  function put(i) {
    const k = items.findIndex(x => x.id === i.id);
    if (k < 0) return refresh();
    items[k] = i;
    const old = els.get(i.id), open = old && $('details[open]', old);
    if (old && !old.contains(document.activeElement) && !open) renew(old, i);
    else if (old && old.dataset.state !== i.state) renew(old, i);
    foot();
  }
  function all(q) {
    const before = new Map(items.map(i => [i.id, i]));
    items = q.items; checking = !!q.checking; downloading = !!q.downloading; notice = q.notice || null; check = q.check || null; tell();
    const now = new Set(items.map(i => i.id)); for (const id of [...els.keys()]) if (!now.has(id)) els.delete(id);
    for (const i of items) { const el = els.get(i.id); if (!el) els.set(i.id, row(i)); else if (!same(before.get(i.id), i)) renew(el, i); }
    arrange(queue, items.length ? items.map(i => els.get(i.id))
      : [h('div.empty', {}, h('b', {}, 'Nothing in the queue'), 'Paste a link above to begin. Check finds the videos you already have, Download gets the rest.')]);
    foot();
  }
  let drawing = false;
  function foot() {        // at most once per frame, however fast the news comes
    if (!drawing) { drawing = true; requestAnimationFrame(() => { drawing = false; footNow(); }); setTimeout(() => { if (drawing) { drawing = false; footNow(); } }, 500); }
  }
  function footNow() {
    const c = s => items.filter(i => i.state === s).length;
    const speed = items.reduce((a, i) => a + (i.state === 'running' && i.speed || 0), 0);
    const open = c('unchecked') + c('unsure'), fresh = c('new'), set = (b, k, text) => { b.hidden = !k; b.textContent = text(k.toLocaleString()); };
    set(checkBtn, checking ? 0 : open, k => `Check ${k}`); checkStop.hidden = !checking; checkBtn.classList.toggle('go', !fresh && !downloading);
    // During a check it can be pressed early: what turns out to be new then follows by itself.
    set(getBtn, fresh, k => `Download ${k} new`); getStop.hidden = !downloading;
    set(blindBtn, open, k => `Download ${k} unchecked`); set(failedBtn, c('failed'), k => `Retry ${k} failed`);
    const landed = items.filter(i => i.state === 'done' && i.path && !skipped(i)).length; landedBtn.hidden = !landed; landedBtn.textContent = `See ${landed} just landed`;
    $('#navQueue').textContent = open + fresh + c('running') + c('waiting') + c('paused') || '';
    note.textContent = [c('running') && `${c('running')} downloading`, speed && size(speed) + '/s', `saving to ${State.workdir}`].filter(Boolean).join(' · '); note.title = State.workdir;
  }
  const refresh = () => OVM.call('downloads.queue').then(all, oops);

  let dragId = null;
  queue.addEventListener('dragstart', e => { const r = e.target.closest('.it'); dragId = r && r.dataset.id; r && r.classList.add('drag'); });
  queue.addEventListener('dragover', e => { if (!dragId) return; e.preventDefault(); queue.querySelectorAll('.over').forEach(x => x.classList.remove('over')); const r = e.target.closest('.it'); r && r.classList.add('over'); });
  queue.addEventListener('dragend', () => { dragId = null; queue.querySelectorAll('.over,.drag').forEach(x => x.classList.remove('over', 'drag')); });
  queue.addEventListener('drop', guard(async e => {
    const r = e.target.closest('.it'); if (!dragId || !r || r.dataset.id === dragId) return;
    e.preventDefault(); const ids = items.map(i => String(i.id)), id = dragId; ids.splice(ids.indexOf(id), 1); ids.splice(ids.indexOf(r.dataset.id), 0, id);
    await OVM.call('downloads.reorder', { ids: ids.map(x => items.find(i => String(i.id) === x).id) });
  }));
  root.addEventListener('dragover', e => { if (!dragId) e.preventDefault(); });
  root.addEventListener('drop', e => { if (dragId) return; const t = e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text'); if (/https?:/.test(t)) { e.preventDefault(); box.value = t; go(false); } });

  root.append(h('div.pad', {}, h('h1', {}, 'Download'),
    h('div.row', {}, box, btn('Add to queue', () => go(false)), btn('Download now', () => go(true), 'go')),
    h('div.row.wrap', { style: 'margin-top:9px' }, preset, btn('Exact quality', exact, 'q', { title: 'Choose among the qualities the site has for this video' }), btn('Options', () => { more.hidden = !more.hidden; }, 'q'), h('span.dim.cut.grow', { id: 'dlFolder' }), btn('Change folder', guard(() => chooseFolder()), 'q')),
    more, found, news, h('div.card', {}, h('div.row', { style: 'margin-bottom:9px' }, h('h2.grow', {}, 'Queue'), btn('Clear done', guard(() => OVM.call('downloads.clear_done')), 'q s')), queue)),
  h('div.foot', {}, checkBtn, checkStop, getBtn, getStop, blindBtn, failedBtn, landedBtn, note));

  OVM.on('downloads.item', put); OVM.on('downloads.queue', all); OVM.on('downloads.check', c => { check = c; tell(); }); OVM.on('connected', refresh);
  return {
    async init() {
      const s = State.info.settings;
      f.own.checked = !!s.own_folder; f.thumb.checked = !!s.embed_thumb; if (s.limit_rate) f.rate.value = +(s.limit_rate / 1048576).toFixed(2);
      presets = await OVM.call('downloads.presets');
      const group = (t, kind) => { const l = presets.filter(p => (p.kind || 'video') === kind); return l.length && h('optgroup', { label: t }, ...l.map(p => h('option', { value: p.id }, p.label))); };
      preset.append(...[group('Video', 'video'), group('Sound', 'audio')].filter(Boolean)); if (s.preset && presets.some(p => p.id === s.preset)) preset.value = s.preset;
      this.folder(); await refresh();
    },
    folder() { $('#dlFolder').textContent = 'Saving to ' + State.workdir; foot(); },
    show() { box.focus(); },
  };
})();
