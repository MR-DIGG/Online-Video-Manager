// Settings screen: defaults and the helper programs.
Screens.settings = (() => {
  const root = $('#settings'), tools = h('div'), up = btn('Update tools', () => update());
  const first = h('input', { type: 'checkbox', onchange: guard(async () => { State.info.settings = await OVM.call('shell.set', { values: { show_list_first: first.checked } }); }) });
  const par = h('select', { onchange: guard(() => OVM.call('shell.set', { values: { parallel: +par.value } })) }, ...[1, 2, 3, 4].map(n => h('option', { value: n }, String(n))));
  let running = false;
  async function load() {
    try { const t = await OVM.call('downloads.tools'); tools.replaceChildren(h('table', {}, ...t.map(x => h('tr', {}, h('td', {}, x.name), h('td' + (x.version ? '.green' : '.red'), {}, x.version || 'Missing'), h('td.dim', {}, x.why))))); } catch (e) { tools.replaceChildren(h('p.dim', {}, e.message)); }
  }
  async function update() {
    if (running) return; running = up.disabled = true;
    try {
      const r = await track('Updating tools', cb => OVM.job('downloads.update_tools', {}, cb)).done; const bad = (r && r.problems) || [];
      if (bad.length) oops({ message: `Couldn't update ${bad.map(x => x.id).join(', ')}. The rest is up to date.`, detail: bad.map(x => `${x.message} ${x.detail}`).join('\n') });
      else toast('The tools are up to date.', 'ok'); } catch (e) { oops(e); } finally { running = up.disabled = false; load(); }
  }
  root.append(h('div.pad', {}, h('h1', {}, 'Settings'),
    h('div.card', {}, h('h2', {}, 'Downloads'), h('p', {}, h('label.c', {}, first, 'Show the list before downloading a playlist')), h('p', {}, h('label.c', {}, 'Downloads at the same time', par))),
    h('div.card', {}, h('div.row', {}, h('h2.grow', {}, 'Helper programs'), up), h('p.dim', {}, 'The app needs these to download and edit videos.'), tools),
    h('div.card', {}, h('h2', {}, 'What the app saves'), h('p', {}, 'Only these settings: your folder, quality, naming pattern and window size. It keeps no history, lists or logs.'), h('p.dim', { id: 'version' }))));
  return { init() { const s = State.info.settings; first.checked = !!s.show_list_first; par.value = s.parallel || 1; $('#version').textContent = `Version ${State.info.version}`; }, show: load, update };
})();
