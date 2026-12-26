// Menu, Multiplay's frame, and start-up.
Screens.multiplay = (() => {
  const root = $('#multiplay'); let frame = null, ready = false, wait = null, played = '';
  const WIN = new URLSearchParams(location.search).get('win');
  const send = m => { if (ready) frame.contentWindow.postMessage(m, location.origin); };
  // The wall asks for the whole window: the menu goes, and the window follows.
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || !frame || e.source !== frame.contentWindow || !e.data || e.data.type !== 'fullscreen') return;
    document.body.classList.toggle('full', e.data.on);
    OVM.call('shell.fullscreen', { win: WIN, on: e.data.on }).catch(() => {
      if (e.data.on) document.documentElement.requestFullscreen().catch(() => {}); else if (document.fullscreenElement) document.exitFullscreen();
    });
  });
  document.addEventListener('fullscreenchange', () => { if (!document.fullscreenElement && document.body.classList.contains('full')) { document.body.classList.remove('full'); send({ type: 'fullscreen', on: false }); } });
  function open() {
    if (frame) return;
    frame = h('iframe', { src: OVM.url('multiplay/index.html?embed=1' + (WIN ? '&win=' + WIN : '')), title: 'Multiplay', allow: 'fullscreen; autoplay' });
    frame.addEventListener('load', () => { ready = true; const m = wait; wait = null; send({ type: 'visible', on: root.classList.contains('on') }); if (m) send(m); });
    root.append(frame);
  }
  return {
    init() {}, folder() {},
    show() { const first = !frame; open(); if (first && !wait) wait = { type: 'play', folders: [State.workdir], paths: [] }; send({ type: 'visible', on: true }); frame.focus(); },
    hide() { send({ type: 'visible', on: false }); },
    play(what) { const m = { type: 'play', ...what }; if (ready) { go('multiplay'); send(m); } else { wait = m; go('multiplay'); } },
  };
})();

// The build's start check fails if a screen is missing or a script broke.
const problems = ['download', 'folder', 'cleanup', 'multiplay', 'settings'].filter(n => !Screens[n]).map(n => n + ' screen is missing');
window.addEventListener('error', e => problems.push(e.message));

let current = null;
function go(name) {
  if (name === current) return;
  if (current && Screens[current].hide) Screens[current].hide();
  current = name;
  document.querySelectorAll('.screen').forEach(s => s.classList.toggle('on', s.id === name));
  document.querySelectorAll('nav > button').forEach(b => { const on = b.dataset.go === name; b.classList.toggle('on', on); b.setAttribute('aria-current', on ? 'page' : 'false'); });
  if (Screens[name].show) Screens[name].show();
}
document.querySelectorAll('nav > button').forEach(b => b.addEventListener('click', () => go(b.dataset.go)));

async function setFolder(p) { try { await OVM.call('shell.set', { values: { workdir: p } }); } catch (e) { oops(e); } }
async function chooseFolder() { const p = await OVM.call('shell.pick_folder', { start: State.workdir }); if (p) await setFolder(p); }
OVM.on('shell.workdir', p => { State.workdir = p; for (const s of Object.values(Screens)) s.folder && s.folder(); });
window.addEventListener('contextmenu', e => { if (!e.target.matches('input,textarea,pre')) e.preventDefault(); });
// Dropping a file on the window must not navigate away from the app.
window.addEventListener('dragover', e => e.preventDefault()); window.addEventListener('drop', e => e.preventDefault());

(async () => {
  State.info = await OVM.call('shell.info'); State.workdir = State.info.workdir;
  for (const s of Object.values(Screens)) { try { await s.init(); } catch (e) {
    // While 2.0 is being put together, a part may not be there yet.
    if (!(e.code === 'no_such_function' && State.info.version.endsWith('-dev'))) problems.push(e.message);
    oops(e);
  } }
  go('download'); document.body.dataset.ready = '1';
  OVM.call('shell.ready', { problems }).catch(() => {});
})().catch(oops);
