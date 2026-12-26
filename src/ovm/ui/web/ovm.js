// Shared by every page of the app. Plain script: gives you `OVM`.
(() => {
  // Pages live at http://127.0.0.1:<port>/<token>/<part>/...
  const base = location.origin + '/' + location.pathname.split('/')[1] + '/';
  const listeners = new Map();   // event kind -> Set of functions
  const waiting = new Map();     // job id -> {resolve, reject, onProgress}

  class OvmError extends Error {
    constructor(e) { super(e.message); this.code = e.code; this.detail = e.detail || ''; this.action = e.action || null; }
  }

  // await OVM.call('folder.list', {path}) -> result, or throws OvmError
  async function call(name, args = {}) {
    let r;
    try {
      r = await fetch(base + 'api/' + name, { method: 'POST', body: JSON.stringify(args) });
      r = await r.json();
    } catch (e) {
      throw new OvmError({ code: 'offline', message: 'The app stopped responding.', detail: String(e) });
    }
    if (!r.ok) throw new OvmError(r.error);
    return r.result;
  }

  function on(kind, fn) {
    if (!listeners.has(kind)) listeners.set(kind, new Set());
    listeners.get(kind).add(fn);
    return () => listeners.get(kind).delete(fn);
  }
  function fire(kind, data) { (listeners.get(kind) || []).forEach(fn => { try { fn(data); } catch (e) { console.error(e); } }); }

  function settle(j) {
    const w = waiting.get(j.id);
    if (!w) return;
    if (j.state === 'running') { w.onProgress && w.onProgress(j); return; }
    waiting.delete(j.id);
    if (j.state === 'done') w.resolve(j.result);
    else w.reject(new OvmError(j.error || { code: 'cancelled', message: 'Cancelled.' }));
  }

  // const t = OVM.job('folder.scan_duplicates', {folders}, j => bar(j.percent, j.text));
  // const result = await t.done;     t.cancel();
  function job(name, args = {}, onProgress) {
    let id = null, stop = false;
    const done = call(name, args).then(r => new Promise((resolve, reject) => {
      id = r.job;
      waiting.set(id, { resolve, reject, onProgress });
      if (stop) call('jobs.cancel', { id }).catch(() => {});
      call('jobs.get', { id }).then(settle, reject);    // it may already be over
    }));
    return { done, cancel() { stop = true; if (id) call('jobs.cancel', { id }).catch(() => {}); } };
  }

  let source;
  function connect() {
    source = new EventSource(base + 'events');
    source.onopen = () => { for (const id of waiting.keys()) call('jobs.get', { id }).then(settle, () => {}); fire('connected', null); };
    source.onmessage = m => { const { kind, data } = JSON.parse(m.data); if (kind === 'job') settle(data); fire(kind, data); };
    source.onerror = () => { if (source.readyState === 2) setTimeout(connect, 1000); };
  }
  connect();

  window.OVM = { call, job, on, base, url: p => base + p, OvmError };
})();
