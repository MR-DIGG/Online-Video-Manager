// The controls around the wall: panel, bottom bar, tile buttons, shortcuts,
// and talking to the rest of the app. Builds itself from the lists below.
(() => {
  const $ = id => document.getElementById(id), S = Wall.S, query = new URLSearchParams(location.search);
  const EMBED = query.has('embed'), WIN = query.get('win');
  const make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  let source = { folders: [], paths: [] }, ready = false, playing = false;

  // ---------- words ----------
  function time(s) {
    if (s < 60) return (Math.round(s * 10) / 10) + ' s';
    s = Math.round(s);
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = String(s % 60).padStart(2, '0');
    return h ? `${h}:${String(m).padStart(2, '0')}:${x}` : `${m}:${x}`;
  }
  const count = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
  let statusTimer;
  function status(text, stay) {
    $('status').textContent = $('status').title = text;
    clearTimeout(statusTimer);
    if (!stay) statusTimer = setTimeout(() => { $('status').textContent = summary(); }, 7000);
  }
  function summary() {
    if (!Wall.running || Wall.ended) return '';
    const lim = Wall.wallLimit();
    return isFinite(lim) ? `${time(Math.max(0, Math.ceil(lim - Wall.elapsed)))} left` : '';
  }
  setInterval(() => { if (!statusTimer || !$('status').textContent || / left$/.test($('status').textContent)) $('status').textContent = summary(); }, 1000);
  const oops = e => status(e.message || String(e));

  // ---------- what a changed setting does ----------
  let rebuildTimer;
  const apply = {
    none() {}, look: Wall.applyLook, speed: Wall.applySpeed, clip: Wall.applyClipLength, sound: Wall.sound, layout: Wall.relayout,
    rebuild() { clearTimeout(rebuildTimer); rebuildTimer = setTimeout(() => { if (Wall.running && !Wall.ended) Wall.rebuild(); }, 250); },
    length() { if (Wall.ended) Wall.start(); else Wall.resetElapsed(); },          // the new length counts from now
    pool() { refresh(); measure(); },
  };

  // ---------- building blocks ----------
  const refreshers = [];
  const refresh = () => refreshers.forEach(fn => fn());
  const read = k => k === 'dur' ? S.dur[S.mode] : S[k];
  const write = (k, v) => { if (k === 'dur') S.dur[S.mode] = v; else S[k] = v; };
  function item(only, ...kids) {
    const e = make('div', { className: 'item' }, ...kids);
    if (only) refreshers.push(() => { e.hidden = typeof only === 'function' ? !only() : !only.includes(S.mode); });
    return e;
  }
  // steps: [from, to, step], or a function giving a list of values (uneven steps)
  function slider(k, name, steps, show, act, only) {
    const val = make('span'), list = typeof steps === 'function' ? steps : null, fixed = list ? null : steps;
    const input = make('input', { type: 'range' });
    input.setAttribute('aria-label', name);
    if (fixed) Object.assign(input, { min: fixed[0], max: fixed[1], step: fixed[2] });
    const draw = () => {
      if (list) {
        const l = list(); input.min = 0; input.max = l.length - 1; input.step = 1;
        let i = l.indexOf(read(k)); if (i < 0) i = l.findIndex(x => x >= read(k)); input.value = i < 0 ? l.length - 1 : i;
      } else input.value = read(k);
      val.textContent = show(read(k)); input.setAttribute('aria-valuetext', val.textContent);
    };
    input.oninput = () => { write(k, list ? list()[+input.value] : +input.value); val.textContent = show(read(k)); (apply[act] || act)(); };
    refreshers.push(draw);
    return item(only, make('div', { className: 'name' }, make('span', { textContent: name }), val), input);
  }
  function choice(k, name, options, act, only, three) {
    const box = make('div', { className: 'opts' + (three ? ' three' : '') });
    const btns = options.map(([v, text, title]) => {
      const b = make('button', { textContent: text, title: title || '' });
      b.onclick = () => { if (read(k) === v) return; write(k, v); refresh(); (apply[act] || act)(); };
      box.append(b); return [v, b];
    });
    refreshers.push(() => btns.forEach(([v, b]) => { b.classList.toggle('on', read(k) === v); b.setAttribute('aria-pressed', read(k) === v); }));
    return item(only, ...(name ? [make('div', { className: 'name' }, make('span', { textContent: name }))] : []), box);
  }
  function select(k, name, options, act, only) {
    const s = make('select');
    s.setAttribute('aria-label', name);
    options.forEach(([v, t]) => s.append(make('option', { value: v, textContent: t })));
    s.onchange = () => { write(k, typeof options[0][0] === 'number' ? +s.value : s.value); refresh(); (apply[act] || act)(); };
    refreshers.push(() => { s.value = read(k); });
    return item(only, make('div', { className: 'name' }, make('span', { textContent: name })), s);
  }
  function tick(k, name, act, only) {
    const c = make('input', { type: 'checkbox' });
    c.onchange = () => { write(k, c.checked); refresh(); (apply[act] || act)(); };
    refreshers.push(() => { c.checked = read(k); });
    return item(only, make('label', { className: 'tick' }, c, name));
  }
  const ICON = {                           // each layout as a tiny picture, 24 x 14
    collage: [[1, 2, 10, 6], [8, 5, 9, 6], [14, 1, 8, 5], [3, 9, 7, 4]], columns: [[1, 1, 6, 12], [9, 1, 6, 12], [17, 1, 6, 12]],
    grid: [[1, 1, 6, 5], [9, 1, 6, 5], [17, 1, 6, 5], [1, 8, 6, 5], [9, 8, 6, 5], [17, 8, 6, 5]], spotlight: [[1, 1, 15, 12], [18, 1, 5, 3], [18, 5.5, 5, 3], [18, 10, 5, 3]],
    mosaic: [[1, 1, 9, 7], [1, 10, 5, 3], [8, 10, 9, 3], [12, 1, 11, 3], [12, 6, 5, 2], [19, 6, 4, 7]], one: [[2, 1, 20, 12]],
    drift: [[-3, 1, 9, 5], [8, 1, 9, 5], [19, 1, 9, 5], [2, 8, 9, 5], [13, 8, 9, 5]], echo: [[1, 0.5, 22, 13], [5, 2.8, 14, 8.4], [8.500, 4.700, 7, 4.600]],
    beat: [[1, 8, 3, 5], [6, 3, 3, 10], [11, 6, 3, 7], [16, 1, 3, 12], [21, 7, 2, 6]], compare: [[1, 1, 10.5, 12], [12.500, 1, 10.500, 12]] };
  const picture = m => `<svg viewBox="0 0 24 14" aria-hidden="true">${ICON[m].map(([x, y, w, h]) => `<rect x="${x}" y="${y}" width="${w}" height="${h}"/>`).join('')}</svg>`;

  // ---------- the panel ----------
  const CLIPS = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 45, 60, 90, 120, 180, 300, 600, 0];
  const WALLS = [5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600, 900, 1200, 1800, 2700, 3600, 5400, 7200, 10800];
  const wallSteps = () => {
    const full = S.mode === 'collage' ? Wall.fullLength() : 0;
    return [...WALLS.filter(s => !full || s < full || s === S.wallLen), 0];
  };
  const LENGTHS = [1, 2, 3, 5, 7, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 300, 420, 600, 900, 1200, 1800, 2700, 3600, 5400, 7200];
  const MODES = [['collage', 'Collage', 'Overlapping short clips'], ['columns', 'Columns', 'Full videos side by side'],
    ['grid', 'Grid', 'Equal tiles in rows and columns'], ['spotlight', 'Spotlight', 'One large video, small ones beside it'],
    ['mosaic', 'Mosaic', 'Mixed sizes that fill the screen'], ['one', 'One by one', 'A single video at a time'],
    ['drift', 'Drift', 'Tiles slide slowly across'], ['echo', 'Echo', 'One video with its own past drawn into it'],
    ['beat', 'Beat', 'Clips change in time with music'], ['compare', 'Compare', 'Copies of a video at the same moment, to pick the better one']];
  const SLOTS = ['columns', 'grid', 'mosaic', 'spotlight', 'one', 'beat', 'drift'];
  const pct = v => Math.round(v * 100) + '%', px = v => v + ' px', plain = v => String(v), sec = v => v.toFixed(1) + ' s';

  const notCompare = () => S.mode !== 'compare';
  const modeBox = make('div', { className: 'opts' });
  MODES.forEach(([m, text, title], i) => {
    const b = make('button', { title: `${title} (key ${(i + 1) % 10})`, innerHTML: picture(m) + `<span>${text}</span>` });
    b.onclick = () => { Wall.setMode(m); $('setups').textContent = 'Quick setups'; };
    refreshers.push(() => { b.classList.toggle('on', S.mode === m); b.setAttribute('aria-pressed', S.mode === m); });
    modeBox.append(b);
  });
  const about = make('p', { className: 'note', style: 'margin:8px 0 14px' });
  refreshers.push(() => { about.textContent = MODES.find(m => m[0] === S.mode)[2] + '.'; });

  const musicName = make('div', { className: 'note', textContent: 'No music chosen' });
  const musicPick = make('button', { textContent: 'Choose music…' }), musicOff = make('button', { textContent: 'Remove', hidden: true });
  musicPick.onclick = () => $('musicFile').click();
  $('musicFile').onchange = () => { const f = $('musicFile').files[0]; $('musicFile').value = ''; if (f) { if (S.audio !== 'music' && S.mode !== 'beat') S.audio = 'music'; Wall.setMusic(f); refresh(); } };
  musicOff.onclick = () => { if (S.audio === 'music') S.audio = 'none'; Wall.setMusic(null); refresh(); };
  let musicOn = false;
  Wall.on('music', m => {
    musicOn = !!m; musicOff.hidden = !m;
    musicName.textContent = !m ? 'No music chosen' : m.finding ? `${m.name}: finding the beat…`
      : m.failed ? `${m.name}: ${/too/.test(m.failed) ? 'too long to find the beat' : 'no beat found'}. Beat mode uses the steady tempo.`
      : m.beats ? `${m.name}: about ${Math.round(m.bpm)} beats a minute` : `${m.name}: no clear beat. Beat mode uses the steady tempo.`;
    refresh();
  });
  const taps = [], tap = make('button', { textContent: 'Tap the tempo', title: 'Click in time with the music' });
  tap.onclick = () => {
    const now = performance.now();
    if (taps.length && now - taps[taps.length - 1] > 2500) taps.length = 0;
    taps.push(now); if (taps.length > 8) taps.shift();
    if (taps.length > 2) { S.bpm = Math.max(40, Math.min(200, Math.round(60000 * (taps.length - 1) / (now - taps[0])))); refresh(); }
  };
  const musicItem = item(() => S.mode === 'beat' || S.audio === 'music', make('div', { className: 'name' }, make('span', { textContent: 'Music' })),
    make('div', { className: 'opts', style: 'margin-bottom:5px' }, musicPick, musicOff), musicName);
  const cmpPick = make('button', { textContent: 'Choose copies…', className: 'wide' });
  const pickCopies = () => choose({ head: 'Choose two to four copies to compare', max: 4, min: 2, ticked: S.picks, ok: 'Compare', done: p => { S.picks = p; if (p.length > 2 && S.view === 'slider') S.view = 'side'; Wall.start(); } });
  cmpPick.onclick = pickCopies;

  const TABS = [
    ['Layout', modeBox, about, musicItem,
      slider('cov', 'Screen coverage', [0.05, 1.5, 0.05], pct, 'rebuild', ['collage']),
      slider('size', 'Tile size', [0.08, 0.8, 0.01], pct, 'rebuild', ['collage']),
      slider('vari', 'Size variation', [0, 1, 0.05], pct, 'rebuild', ['collage']),
      select('sizeBy', 'Size by', [['area', 'Same area for every clip'], ['width', 'Same width'], ['native', 'Sharper videos are larger']], 'rebuild', ['collage']),
      slider('cols', 'Columns', [1, 8, 1], plain, 'layout', ['columns']),
      slider('gRows', 'Rows', [1, 6, 1], plain, 'layout', ['grid']),
      slider('gCols', 'Columns', [1, 6, 1], plain, 'layout', ['grid']),
      slider('mTiles', 'Tiles', [2, 20, 1], plain, 'layout', ['mosaic']),
      slider('small', 'Small videos', [1, 12, 1], plain, 'layout', ['spotlight']),
      choice('side', 'Large video', [['left', 'Left'], ['middle', 'Middle'], ['right', 'Right']], 'layout', ['spotlight'], true),
      slider('lanes', 'Rows', [1, 6, 1], plain, 'rebuild', ['drift']),
      slider('driftSpeed', 'Sliding speed', [10, 300, 5], v => v < 40 ? 'very slow' : v < 90 ? 'slow' : v < 170 ? 'medium' : 'fast', 'none', ['drift']),
      choice('driftDir', 'Direction', [['left', 'Left'], ['right', 'Right'], ['alternate', 'Both']], 'rebuild', ['drift'], true),
      choice('echo', 'Echo style', [['tunnel', 'Tunnel', 'Each older moment is a smaller frame inside the last'], ['trails', 'Trails', 'Movement leaves a soft trail'],
        ['ripple', 'Ripple', 'Time spreads outward in rings'], ['strips', 'Strips', 'Time spreads sideways from the middle']], 'none', ['echo']),
      slider('echoes', 'Echoes', [2, 16, 1], plain, 'none', ['echo']),
      slider('delay', 'Time between echoes', [0.03, 0.5, 0.01], v => v.toFixed(2) + ' s', 'none', ['echo']),
      tick('metronome', 'Metronome', 'none', ['beat']),
      slider('bpm', 'Steady tempo', [40, 200, 1], v => v + ' a minute', 'none', () => S.mode === 'beat' && !Wall.beats.length),
      item(() => S.mode === 'beat' && !Wall.beats.length, tap),
      slider('bTiles', 'Tiles', [1, 14, 1], plain, 'layout', ['beat']),
      choice('every', 'Change on', [[1, 'Every beat'], [2, 'Every 2nd'], [4, 'Every 4th'], [8, 'Every 8th']], 'none', ['beat']),
      choice('beatAll', 'What changes', [[false, 'One tile'], [true, 'All tiles']], 'none', ['beat']),
      tick('pulse', 'Wall pulses on the beat', 'none', ['beat']),
      item(['compare'], cmpPick),
      choice('view', 'View', [['slider', 'Slider', 'Both in one place, with a line to drag between them'], ['side', 'Side by side'], ['flip', 'Flip', 'One at a time in the same place; click to switch']],
        () => { if (S.view === 'slider' && S.picks.length > 2) S.view = 'side'; refresh(); Wall.relayout(); }, ['compare'], true)],
    ['Clips',
      slider('dur', 'Clip length', () => CLIPS, v => v ? time(v) : 'full length', 'clip', () => Wall.usesClipLength(S.mode)),
      choice('sync', 'Change clips', [[false, 'In turn'], [true, 'Together']], 'clip', () => ['collage', 'columns', 'grid', 'mosaic'].includes(S.mode) && !!Wall.durOf()),
      slider('speed', 'Speed', [0.25, 2, 0.05], v => +v.toFixed(2) + 'x', 'speed'),
      select('order', 'Order', [['random', 'Random'], ['name', 'By name'], ['newest', 'Newest first']], 'none', notCompare),
      tick('noRepeat', 'No repeats until everything has played', 'none', () => S.order === 'random' && notCompare()),
      select('startAt', 'Clips start', [['random', 'Anywhere in the video'], ['beginning', 'At the beginning'], ['intro', 'After the intro'], ['middle', 'In the middle']], 'none', notCompare),
      slider('wallLen', 'Wall length', wallSteps, v => {
        if (v) return time(v);
        const lim = Wall.wallLimit();
        return S.mode === 'collage' ? 'full length' + (isFinite(lim) ? ` (${time(Math.ceil(lim))})` : '') : 'no limit';
      }, 'length'),
      tick('again', 'Start again when it finishes', 'none')],
    ['Look',
      choice('fit', 'Fit', [['cover', 'Fill the tile'], ['contain', 'Whole picture']], 'look', [...SLOTS, 'echo']),
      choice('trans', 'Between clips', [['fade', 'Fade'], ['cut', 'Cut'], ['slide', 'Slide'], ['zoom', 'Zoom']], 'none', [...SLOTS, 'collage']),
      slider('transLen', 'Change takes', [0.1, 3, 0.1], sec, 'none', () => S.trans !== 'cut' && notCompare() && S.mode !== 'echo'),
      slider('gap', 'Gaps', [0, 40, 1], px, 'look', SLOTS),
      slider('round', 'Rounded corners', [0, 60, 1], px, 'look', [...SLOTS, 'collage']),
      choice('titles', 'Titles', [['off', 'Off'], ['start', 'At start'], ['always', 'Always']], 'look', notCompare, true),
      select('color', 'Color', [['none', 'Original'], ['bw', 'Black and white'], ['contrast', 'Strong black and white'], ['silent', 'Old film'], ['sepia', 'Sepia'], ['warm', 'Warm'], ['cool', 'Cool'], ['vivid', 'Vivid'], ['faded', 'Faded'], ['dim', 'Dim']], 'look', notCompare),
      item(['compare'], make('p', { className: 'note', textContent: 'Compare shows the copies exactly as they are, so there is nothing to set here.' }))],
    ['Videos', make('div', { id: 'from' })],
  ];
  const tabs = make('div', { className: 'tabs' }), pages = TABS.map(([name, ...kids], i) => {
    const b = make('button', { textContent: name }), page = make('section', { hidden: i > 0 }, ...kids);
    b.setAttribute('role', 'tab');
    b.onclick = () => pages.forEach((p, k) => { p.page.hidden = k !== i; p.b.classList.toggle('on', k === i); p.b.setAttribute('aria-selected', k === i); });
    tabs.append(b);
    return { b, page };
  });
  tabs.setAttribute('role', 'tablist');
  $('panel').append(tabs, ...pages.map(p => p.page));
  pages[0].b.click();

  // ---------- play from ----------
  const section = (name, open, ...kids) => make('details', { open }, make('summary', { textContent: name }), ...kids);
  const srcList = make('div'), total = make('p', { className: 'note' }), weights = make('div'), trouble = make('div');
  const addFolder = make('button', { textContent: 'Add folder…' }), pickSome = make('button', { textContent: 'Choose videos…' });
  $('from').append(srcList, make('div', { className: 'opts', style: 'margin-bottom:8px' }, addFolder, pickSome), total,
    slider('minLen', 'At least this long', () => [0, ...LENGTHS], v => v ? time(v) : 'any length', () => { if (S.maxLen && S.maxLen < S.minLen) { S.maxLen = S.minLen; refresh(); } drawTotal(); }),
    slider('maxLen', 'At most this long', () => [...LENGTHS, 0], v => v ? time(v) : 'any length', () => { if (S.maxLen && S.minLen > S.maxLen) { S.minLen = S.maxLen; refresh(); } drawTotal(); }),
    choice('shape', 'Shape', [['any', 'Any'], ['wide', 'Wide'], ['tall', 'Tall'], ['square', 'Square']], 'pool'), weights, trouble);
  addFolder.onclick = async () => {
    try {
      const p = await OVM.call('shell.pick_folder', { win: WIN });
      if (p) await open({ folders: [...source.folders, p], paths: source.paths }, true);
    } catch (e) { oops(e); }
  };
  pickSome.onclick = () => choose({ head: 'Choose videos to play', ticked: Wall.only.size ? [...Wall.only] : [], min: 0, ok: 'Play these',
    done: p => { Wall.setOnly(p); refresh(); if (Wall.running) Wall.start(); } });
  function drawSources() {
    srcList.replaceChildren(...source.folders.map(f => {
      const x = make('button', { textContent: '×', title: 'Stop playing from this folder', hidden: source.folders.length + (source.paths.length ? 1 : 0) < 2 });
      x.onclick = () => open({ folders: source.folders.filter(o => o !== f), paths: source.paths }, true).catch(oops);
      return make('div', { className: 'src' }, make('div', { textContent: '\u200e' + f, title: f }), x);
    }), ...(source.paths.length ? [make('div', { className: 'src' }, make('div', { textContent: count(source.paths.length, 'chosen video') }))] : []));
  }
  function drawWeights() {
    weights.replaceChildren();
    if (Wall.folders.length < 2) return;
    const even = make('input', { type: 'checkbox', checked: S.evenFolders });
    even.onchange = () => { S.evenFolders = even.checked; };
    const list = Wall.folders.map(g => {
      const v = make('span'), r = make('input', { type: 'range', min: 0, max: 10, step: 0.5, value: g.weight }), row = make('div', { className: 'weight' });
      const draw = () => { v.textContent = g.weight ? 'x' + g.weight : 'off'; row.classList.toggle('off', !g.weight); };
      r.setAttribute('aria-label', 'How often to play ' + g.name);
      r.oninput = () => { g.weight = +r.value; draw(); drawTotal(); };
      row.append(make('div', { className: 'name' }, make('span', { textContent: `${g.name} (${g.files.length})`, title: g.name }), v), r); draw();
      return row;
    });
    weights.append(section(`How often each folder plays (${list.length})`, false, make('label', { className: 'tick' }, even, 'Same share for every folder'), ...list));
  }
  function drawTotal() {
    const all = Wall.files.length, now = Wall.pool().length, unknown = Wall.files.filter(f => f.d === undefined).length;
    total.textContent = !all ? 'No videos here' : (now === all ? count(all, 'video') : `${now} of ${count(all, 'video')}`) + (unknown ? `, reading lengths (${all - unknown} of ${all})` : '');
    total.hidden = false;
  }
  refreshers.push(drawTotal);
  const jobs = new Map();                  // path -> text while converting
  function drawTrouble() {
    trouble.replaceChildren();
    if (Wall.hidden.size) {
      const b = make('button', { className: 'link', textContent: 'Show again' });
      b.onclick = () => { Wall.unhide(); };
      trouble.append(make('div', { className: 'item' }, `${count(Wall.hidden.size, 'video')} hidden. `, b));
    }
    if (Wall.bad.size) {
      const rows = [...Wall.bad].map(f => {
        const b = make('button', { textContent: jobs.get(f.path) || 'Make a playable copy', disabled: jobs.has(f.path) });
        b.onclick = () => convert(f, b);
        return make('div', { className: 'item' }, make('div', { textContent: f.name, title: f.path, style: 'overflow-wrap:anywhere;margin-bottom:4px' }), b);
      });
      trouble.append(section(`Can’t be played (${Wall.bad.size})`, true, make('p', { className: 'note', style: 'margin-top:0', textContent: 'A copy is saved next to the original, which stays as it is.' }), ...rows));
    }
  }
  async function convert(f, b) {
    const show = t => { jobs.set(f.path, t); b.textContent = t; };
    show('Starting…'); b.disabled = true;
    try {
      const made = await OVM.job('multiplay.convert', { path: f.path }, j => show(j.percent === null ? 'Converting…' : `Converting ${Math.round(j.percent)}%`)).done;
      status(`${f.name} now has a copy that plays`);
      const alone = source.paths.includes(f.path);        // not in a played folder: add the copy itself
      await open({ folders: source.folders, paths: alone ? [...source.paths, made.path] : source.paths }, true);
    } catch (e) { oops(e); }
    jobs.delete(f.path); drawTrouble();
  }
  Wall.on('problems', () => { drawTrouble(); drawTotal(); });

  // ---------- getting the files ----------
  let asked = 0, lengthsTag = 0, lengthsJob = null;
  async function open(from, keep) {
    const mine = ++asked, got = await OVM.call('multiplay.open', from);
    if (mine !== asked) return;             // a newer request came in while this one was read
    source = { folders: got.folders, paths: got.paths };
    const had = Wall.files.length;
    Wall.setFiles(got.files, keep);
    ready = true;
    drawSources(); drawWeights(); drawTrouble(); refresh(); notice();
    const need = Wall.files.filter(f => f.d === undefined).map(f => f.path);
    if (lengthsJob) lengthsJob.cancel();
    lengthsTag = Math.random();
    if (need.length) { lengthsJob = OVM.job('multiplay.lengths', { paths: need, tag: lengthsTag }); lengthsJob.done.catch(() => {}); }
    if (Wall.running && !had && Wall.files.length) Wall.start();
  }
  OVM.on('multiplay.lengths', m => {
    if (m.tag !== lengthsTag) return;
    const by = new Map(Wall.files.map(f => [f.path, f]));
    for (const [p, d] of Object.entries(m.lengths)) { const f = by.get(p); if (f && f.d === undefined) f.d = d; }
    refresh();
  });
  // Shape is only known after opening a video, so look only when it is asked for.
  let measuring = false;
  async function measure() {
    if (S.shape === 'any' || measuring) return;
    measuring = true;
    const v = make('video', { muted: true, preload: 'metadata' });
    for (const f of Wall.files) {
      if (f.sized || S.shape === 'any' || Wall.bad.has(f)) continue;
      await new Promise(done => {
        const end = () => { clearTimeout(t); f.sized = true; if (v.videoWidth) { f.w = v.videoWidth; f.h = v.videoHeight; } done(); }, t = setTimeout(end, 6000);
        v.onloadedmetadata = v.onerror = end; v.src = OVM.url(f.url);
      });
      drawTotal();
    }
    v.onerror = v.onloadedmetadata = null; v.removeAttribute('src'); v.load();
    measuring = false;
  }

  // ---------- messages on the wall ----------
  let nothing = false;
  function notice() {
    let head = '', text = '', go = '';
    if (!ready) head = 'Opening the folder…';
    else if (!Wall.files.length) { head = 'No videos here'; text = 'Add a folder that has videos in it.'; go = 'Add folder…'; }
    else if (S.mode === 'compare' && S.picks.length < 2) { head = 'Compare copies of a video'; text = 'Choose two to four, and see the same moment of each.'; go = 'Choose copies…'; }
    else if (Wall.ended) { head = 'The wall has finished'; go = '▶ Play again'; }
    else if (!Wall.running) { head = 'Multiplay'; text = `${count(Wall.pool().length, 'video')} ready in ${source.folders.length === 1 && !source.paths.length ? source.folders[0].split(/[\\/]/).filter(Boolean).pop() : 'your selection'}`; go = '▶ Start wall'; }
    else if (nothing) { head = 'Nothing to play'; text = Wall.bad.size >= Wall.files.length ? 'None of these videos can be played here. The Videos tab can make playable copies.' : 'No video fits these settings. Check the Videos tab.'; }
    $('notice').classList.toggle('off', !head);
    $('noticeHead').textContent = head; $('noticeText').textContent = text; $('noticeGo').textContent = go; $('noticeGo').hidden = !go;
  }
  $('noticeGo').onclick = () => (!Wall.files.length ? addFolder.click() : S.mode === 'compare' && S.picks.length < 2 ? pickCopies() : begin());
  Wall.on('empty', () => { nothing = true; notice(); });
  Wall.on('changed', () => { if (nothing) { nothing = false; notice(); } });
  Wall.on('files', () => { nothing = false; });
  Wall.on('state', () => {
    playing = Wall.running && !Wall.ended;
    if (playing) nothing = nothing && !Wall.tiles.some(t => t.cur);
    const held = playing && Wall.paused;
    Saver.show(held && S.hidePause);
    document.body.classList.toggle('paused', held);
    $('start').textContent = !playing ? '▶ Start wall' : Wall.paused ? '▶ Play' : '❚❚ Pause';
    notice(); refresh(); drawCompare();
  });
  $('saver').onclick = () => { if (Wall.paused) Wall.togglePause(false); };
  Wall.on('settings', () => { refresh(); notice(); drawCompare(); });
  Wall.on('status', t => status(t));

  // ---------- compare: position, zoom and the facts about each copy ----------
  let dragging = false;
  Wall.on('position', p => {
    if (!isFinite(p.length)) return;
    $('seekEnd').textContent = time(Math.floor(p.length)); $('seekNow').textContent = time(Math.max(0, Math.floor(p.now))); $('seekBar').dataset.length = p.length;
    if (!dragging) $('seekBar').value = 1000 * p.now / p.length;
  });
  $('seekBar').oninput = () => { dragging = true; Wall.seek($('seekBar').value / 1000 * ($('seekBar').dataset.length || 0)); };
  $('seekBar').onchange = () => { dragging = false; };
  const zooms = [1, 2, 4].map(z => { const b = make('button', { textContent: z === 1 ? 'Fit' : z + 'x', title: z === 1 ? 'The whole picture' : 'Zoom in. The mouse wheel works too, and dragging looks around.' }); b.onclick = () => Wall.zoomCompare({ z }); return [z, b]; });
  document.querySelector('#compare .zoom').append(...zooms.map(z => z[1]));
  const amount = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GB' : (n / 1048576).toFixed(1) + ' MB';
  let factsFor = '';
  function drawCompare() {
    const on = playing && S.mode === 'compare' && Wall.tiles.length > 1, { z, wipe, front } = Wall.compareAt;
    $('compare').hidden = !on;
    $('line').hidden = !on || S.view !== 'slider';
    if (!on) { factsFor = ''; return; }
    $('line').style.left = wipe * 100 + '%';
    zooms.forEach(([v, b]) => b.classList.toggle('on', Math.abs(z - v) < 0.01));
    const tiles = Wall.tiles, best = fn => { const v = tiles.map(t => t.failed ? 0 : fn(t.file) || 0), top = Math.max(...v); return tiles.map((t, i) => v[i] === top && v.some(x => x < top * 0.98)); };
    const area = best(f => f.w * f.h), rate = best(f => f.size / f.d), long = best(f => f.d);
    const key = JSON.stringify([tiles.map(t => [t.id, t.failed, t.file.w, t.nudge]), S.view, front, S.audio, tiles.indexOf(Wall.picked)]);
    if (key === factsFor) return;
    factsFor = key;
    $('facts').replaceChildren(...tiles.map((t, i) => {
      const f = t.file, fact = (name, text, top) => make('div', { className: top ? 'best' : '' }, make('span', { textContent: name }), make('b', { textContent: text }));
      const open = make('button', { textContent: 'Open' }), hear = make('button', { textContent: 'Hear', title: 'Hear this copy' });
      open.onclick = () => openFile(t); hear.onclick = () => Wall.listen(t);
      hear.classList.toggle('on', S.audio !== 'none' && t.el.classList.contains('loud'));
      const early = make('button', { textContent: '−', title: 'Show this copy a little earlier' }), late = make('button', { textContent: '+', title: 'Show this copy a little later' });
      early.onclick = () => Wall.nudge(t, -0.1); late.onclick = () => Wall.nudge(t, 0.1);
      const card = make('div', { className: 'copy' + (S.view === 'flip' && i === front ? ' on' : '') },
        make('div', { className: 'head', title: f.path }, make('i', { textContent: t.letter }), make('div', { textContent: f.name })),
        ...(t.failed ? [make('p', { className: 'note', textContent: 'This copy can’t be played here.' })] : [make('div', { className: 'nums' },
          fact('Picture', f.w ? `${f.w}×${f.h}` : '…', area[i]), fact('Data', f.d ? (f.size * 8 / f.d / 1e6).toFixed(1) + ' Mbit/s' : '…', rate[i]),
          fact('Length', f.d ? time(Math.round(f.d * 10) / 10) : '…', long[i]), fact('File', amount(f.size)))]),
        make('div', { className: 'row' }, ...(t.failed ? [] : [make('span', { textContent: 'Line up' }), early, make('span', { textContent: (t.nudge > 0 ? '+' : '') + t.nudge.toFixed(1) + ' s' }), late, hear]), open));
      card.onclick = e => { if (S.view === 'flip' && !e.target.closest('button')) Wall.zoomCompare({ front: i }); };
      return card;
    }));
  }
  Wall.on('compare', drawCompare);
  async function openFile(t) {
    try { await OVM.call('shell.open_path', { path: (t.cur ? t.cur.file : t.file).path }); if (!Wall.paused) Wall.togglePause(true); } catch (e) { oops(e); }
  }

  // ---------- buttons on each tile ----------
  const ICONS = {
    pin: 'M8 1.5l4.5 4.5-2 .6-2.4 2.4.2 3L7 13.3 2.7 9 4 7.700l3 .2L9.400 5.500zM4.800 11.200L1.500 14.500', skip: 'M3 3l7 5-7 5zM12.500 3v10', hide: 'M2 8s2.200-4 6-4 6 4 6 4-2.200 4-6 4-6-4-6-4zM2.500 13.500l11-11',
    grow: 'M9.500 2.500h4v4M6.500 13.500h-4v-4M13.500 2.500L9 7M2.500 13.500L7 9', sound: 'M2 6v4h2.500L8 13V3L4.500 6zM10.500 5.500a3.500 3.500 0 010 5M12.500 3.500a6.300 6.300 0 010 9', open: 'M7 3H3v10h10V9M9.500 2.500h4v4M13.500 2.500L7.500 8.500' };
  Wall.on('tile', t => {
    const bar = t.el.querySelector('.bar');
    if (!bar.children.length) {
      const add = (id, text, title, fn) => {
        const b = make('button', { title });
        b.innerHTML = `<svg viewBox="0 0 16 16"><path d="${ICONS[id]}"/></svg><span></span>`;
        b.dataset.act = id; b.lastChild.textContent = text; b.setAttribute('aria-label', title);
        b.onclick = e => { e.stopPropagation(); fn(); b.blur(); };
        bar.append(b);
      };
      const m = S.mode, spot = m === 'collage';
      if (m === 'compare') return;
      if (m !== 'drift') add('pin', 'Pin', spot ? 'Keep this place on the wall; the clips go on changing' : 'Keep this video here', () => Wall.pin(t));
      add('skip', 'Skip', 'Next video in this tile', () => Wall.skip(t)); add('hide', 'Hide', 'Don’t play this video again until the app is closed', () => { Wall.hide(t); status('Hidden for now. The Videos tab can bring it back.'); });
      if (m !== 'one' && m !== 'echo') add('grow', 'Enlarge', 'Fill the wall with this video, or put it back', () => Wall.enlarge(t));
      add('sound', 'Sound', 'Hear only this tile', () => Wall.listen(t));
      add('open', 'Open', 'Open in your usual video player', () => openFile(t));
      new ResizeObserver(() => t.el.classList.toggle('short', t.el.offsetWidth < 470)).observe(t.el);
    }
    bar.querySelectorAll('button').forEach(b => {
      if (b.dataset.act === 'pin') { b.classList.toggle('on', t.pinned); b.title = t.pinned ? (S.mode === 'collage' ? 'Let this tile go like the rest' : 'Let this tile change again') : S.mode === 'collage' ? 'Keep this place on the wall; the clips go on changing' : 'Keep this video here'; }
      if (b.dataset.act === 'grow') b.classList.toggle('on', t === Wall.zoomed);
    });
  });
  Wall.on('sound', () => Wall.tiles.forEach(t => { const b = t.el.querySelector('[data-act=sound]'); if (b) b.classList.toggle('on', t.el.classList.contains('loud')); }));
  Wall.on('sound', () => { drawVolume(); if (S.mode === 'compare') drawCompare(); });

  // ---------- bottom bar ----------
  function begin() { if (!Wall.files.length) return notice(); Wall.start(); refresh(); }
  $('start').onclick = () => { if (!playing) begin(); else Wall.togglePause(); };
  $('shuffle').onclick = () => { if (Wall.files.length) Wall.reshuffle(); };
  $('hidePause').onchange = () => { S.hidePause = $('hidePause').checked; };
  refreshers.push(() => { $('hidePause').checked = S.hidePause; });

  // Volume and where the sound comes from. Turning the volume up turns sound on.
  const SOUND = [['none', 'No sound'], ['big', 'Largest video'], ['newest', 'Newest video'], ['picked', 'Picked video'], ['all', 'All videos'], ['music', 'Music']];
  const SPEAKER = 'M2 6v4h2.500L8 13V3L4.500 6z', WAVES = 'M10.500 5.500a3.500 3.500 0 010 5M12.500 3.500a6.300 6.300 0 010 9', CROSS = 'M11 6l4 4M15 6l-4 4';
  let lastSound = 'big';
  SOUND.forEach(([v, t]) => $('audio').append(make('option', { value: v, textContent: t })));
  function setSound(v) {
    if (S.audio !== 'none') lastSound = S.audio;
    S.audio = v;
    if (v !== 'none' && !S.vol) S.vol = 0.8;
    Wall.sound(); refresh();
    if (v === 'picked' && !Wall.picked) status('Click the speaker on a video to hear it');
  }
  const mute = () => setSound(S.audio === 'none' ? lastSound : 'none');
  $('audio').onchange = () => setSound($('audio').value);
  $('mute').onclick = mute;
  $('vol').oninput = () => {
    S.vol = +$('vol').value;
    if (S.vol && S.audio === 'none' && !(S.mode === 'beat' && musicOn)) setSound(lastSound); else Wall.sound();
  };
  function drawVolume() {
    const off = (S.audio === 'none' && !(S.mode === 'beat' && musicOn)) || !S.vol;
    $('vol').value = S.vol; $('audio').value = S.audio; $('vol').classList.toggle('off', off);
    $('mute').innerHTML = `<svg viewBox="0 0 16 16"><path d="${SPEAKER}${off ? CROSS : WAVES}"/></svg>`;
    $('mute').title = off ? 'Turn the sound on (M)' : 'Turn the sound off (M)'; $('mute').setAttribute('aria-label', $('mute').title);
  }
  refreshers.push(drawVolume);

  // ---------- quick setups ----------
  const sheet = $('gallery').firstElementChild;
  sheet.append(make('h2', { textContent: 'Quick setups' }), ...SETUPS.map(([group, list]) => make('div', { className: 'set' }, make('h3', { textContent: group }),
    make('div', { className: 'cards' }, ...list.map(([name, what, s]) => {
      const b = make('button', { innerHTML: picture(s.mode) }, make('b', { textContent: name }), make('span', { textContent: what }));
      b.onclick = () => { $('gallery').hidden = true; useSetup(name, s); };
      return b;
    })))));
  function useSetup(name, { mode, dur, ...rest }) {
    // Your videos, volume and pause choice stay; everything about the wall is the setup's.
    const { picks, vol, hidePause, minLen, maxLen, shape, evenFolders, wallLen, again } = S;
    Object.assign(S, Wall.defaults(), { picks, vol, hidePause, minLen, maxLen, shape, evenFolders, wallLen, again }, rest, { mode });
    if (dur !== undefined) S.dur[mode] = dur;
    if (musicOn && mode !== 'beat' && rest.audio === undefined) S.audio = 'music';
    $('setups').textContent = 'Setup: ' + name;
    begin();
  }
  $('setups').onclick = () => { $('gallery').hidden = false; sheet.querySelector('button').focus(); };
  document.querySelectorAll('#gallery, #chooser').forEach(o => o.addEventListener('pointerdown', e => { if (e.target === o) o.hidden = true; }));

  // ---------- fullscreen ----------
  let full = false;
  async function setFull(on) {
    if (full === on) return;
    full = on;
    document.body.classList.toggle('bare', on);
    if (EMBED && parent !== window) parent.postMessage({ type: 'fullscreen', on }, location.origin);
    else {
      try { await OVM.call('shell.fullscreen', { win: WIN, on }); }
      catch (e) { if (on) document.documentElement.requestFullscreen().catch(() => {}); else if (document.fullscreenElement) document.exitFullscreen(); }
    }
    Wall.placeAll(); wake();
  }
  document.addEventListener('fullscreenchange', () => { if (!document.fullscreenElement && full) { full = false; document.body.classList.remove('bare'); } });
  $('full').onclick = () => setFull(true);
  let idle;
  function wake() { document.body.classList.remove('idle'); clearTimeout(idle); if (document.body.classList.contains('bare')) idle = setTimeout(() => document.body.classList.add('idle'), 2500); }
  document.addEventListener('pointermove', wake);

  // ---------- choosing videos ----------
  let chooserDone = null;
  function choose({ head, ticked, min, max, ok, done }) {
    const on = new Set(ticked);
    $('chooserHead').textContent = head; $('chooserOk').textContent = ok; $('chooserFind').value = ''; $('chooserAll').hidden = !!max;
    const draw = () => {
      const q = $('chooserFind').value.toLowerCase().split(/\s+/).filter(Boolean);
      const hits = Wall.files.filter(f => q.every(w => f.rel.toLowerCase().includes(w)));
      $('chooserList').replaceChildren(...hits.slice(0, 500).map(f => {
        const c = make('input', { type: 'checkbox', checked: on.has(f.path) });
        c.onchange = () => {
          if (c.checked && max && on.size >= max) { c.checked = false; $('chooserCount').textContent = `Up to ${max} videos`; return; }
          if (c.checked) on.add(f.path); else on.delete(f.path);
          tally();
        };
        return make('label', { title: f.path }, c, make('div', { textContent: f.rel }), make('span', { textContent: f.d ? time(Math.round(f.d)) : '' }));
      }), ...(hits.length > 500 ? [make('p', { className: 'note', style: 'padding:0 10px', textContent: `${hits.length - 500} more. Search to narrow the list.` })] : []));
      $('chooserAll').onclick = () => { hits.forEach(f => on.add(f.path)); draw(); };
      tally();
    };
    const tally = () => { $('chooserCount').textContent = on.size ? `${on.size} ticked` : min ? '' : 'None ticked: everything plays'; $('chooserOk').disabled = on.size < min; };
    $('chooserFind').oninput = draw;
    $('chooserNone').onclick = () => { on.clear(); draw(); };
    chooserDone = () => { $('chooser').hidden = true; done([...on]); };
    draw(); $('chooser').hidden = false; $('chooserFind').focus();
  }
  $('chooserOk').onclick = () => chooserDone();
  $('chooserCancel').onclick = () => { $('chooser').hidden = true; };

  // ---------- keys (they also work while a slider or button has focus) ----------
  document.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target, tag = el.tagName, k = e.key.toLowerCase();
    if (Saver.on) {                          // covered: only Space and Enter do anything
      e.preventDefault(); e.stopPropagation();
      if ((k === ' ' || k === 'enter') && !e.repeat) Wall.togglePause(false);
      return;
    }
    if (k === 'escape') {
      if (!$('chooser').hidden) $('chooser').hidden = true; else if (!$('gallery').hidden) $('gallery').hidden = true;
      else if (Wall.zoomed) Wall.enlarge(null); else setFull(false);
      return;
    }
    if (!$('chooser').hidden || !$('gallery').hidden || (tag === 'INPUT' && !['range', 'checkbox'].includes(el.type))) return;
    if (k === ' ') {
      e.preventDefault(); e.stopPropagation();
      if (el !== document.body && el.blur) el.blur();
      if (!e.repeat) $('start').click();
      return;
    }
    if (tag === 'SELECT') return;
    if (k === 'f') setFull(!full);
    else if (k === 'h') { document.body.classList.toggle('bare'); wake(); }
    else if (k === 's') $('shuffle').click();
    else if (k === 'm') mute();
    else if (k === 'x' && S.mode === 'compare' && S.view === 'flip') Wall.flip();
    else if (/^[0-9]$/.test(k)) Wall.setMode(MODES[(+k + 9) % 10][0]);
    else if ((k === 'arrowleft' || k === 'arrowright') && S.mode === 'one' && tag !== 'INPUT') Wall.step(k === 'arrowleft' ? -1 : 1);
  }, true);
  document.addEventListener('keyup', e => { if (e.key === ' ') e.preventDefault(); }, true);

  // ---------- the rest of the app ----------
  // {type:'play', folders, paths, mode?}: play these now. {type:'visible', on}.
  window.addEventListener('message', async e => {
    if (e.origin !== location.origin || !e.data) return;
    const m = e.data;
    if (m.type === 'visible') Wall.setVisible(!!m.on);
    if (m.type === 'fullscreen' && !m.on && full) { full = false; document.body.classList.remove('bare'); }
    if (m.type === 'play') {
      try {
        Wall.reset(); $('setups').textContent = 'Quick setups'; lastSound = 'big'; pages[0].b.click();   // a new wall: nothing carries over
        if (m.mode && MODES.some(x => x[0] === m.mode)) S.mode = m.mode;
        S.picks = S.mode === 'compare' ? (m.paths || []).slice(0, 4) : [];
        if (S.picks.length > 2) S.view = 'side';
        await open({ folders: m.folders || [], paths: m.paths || [] });
        begin();
      } catch (err) { oops(err); }
    }
  });
  OVM.on('shell.workdir', () => { if (EMBED && !playing) open({}).catch(oops); });

  const problems = [];
  window.addEventListener('error', e => problems.push(e.message));
  (async () => {
    notice(); refresh();
    try {
      await open({ folders: query.getAll('folder') });
      if (!EMBED && !query.has('wait')) begin();
    } catch (e) { ready = true; notice(); oops(e); problems.push(e.message); }
  })().finally(() => { if (!EMBED) OVM.call('shell.ready', { problems }).catch(() => {}); });
})();
