'use strict';
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
$('url').textContent = location.origin + '/';
function msg(t, cls) { $('msg').className = cls || ''; $('msg').textContent = t; }

let cur = localStorage.getItem('ibb_admin_inst') || '';
let state = null;
let lastImg = '';
function choose(id) { cur = id; localStorage.setItem('ibb_admin_inst', id); lastImg = ''; refresh(); }
const withInst = (url) => url + (url.includes('?') ? '&' : '?') + 'inst=' + encodeURIComponent(cur);

async function post(url, body) {
  const r = await fetch(url, { method: 'POST', body, headers: { 'X-IBB': '1' } });
  let j;
  try { j = await r.json(); } catch (e) { j = { error: 'HTTP ' + r.status }; }
  if (j.error) msg(j.error, 'bad');
  await refresh();
  return j;
}
const call = (url, body) => post(withInst(url), body);

function takeFile(input) {
  const f = input.files[0];
  input.value = '';
  return f;
}

async function upload(url, input) {
  const f = takeFile(input);
  if (!f) return;
  msg('Uploading ' + Math.round(f.size / 1024) + ' KB…');
  const j = await call(url, f);
  if (j.error) return;
  if (url === '/api/photo') {
    let t = 'Found ' + j.found.length + ' device(s): ' + j.found.map(n => '#' + n).join(' ');
    if (j.missing.length) t += ' — NOT found: ' + j.missing.map(n => '#' + n).join(' ');
    if (j.unregistered.length) t += ' — markers from devices not in this instance: ' + j.unregistered.join(' ');
    msg(t, j.missing.length ? 'bad' : 'ok');
  } else msg('Content updated.', 'ok');
}

$('b-new').onclick = async () => {
  const name = prompt('Name for the new instance:', 'Instance ' + (state.instances.length + 1));
  if (name === null) return;
  const take = state.devices.length && confirm('Move the ' + state.devices.length + ' device(s) in "' + state.name + '" to the new instance?');
  const j = await post('/api/instance/new?name=' + encodeURIComponent(name) + (take ? '&take=' + encodeURIComponent(cur) : ''));
  if (j.id) choose(j.id);
};
$('b-rename').onclick = () => {
  const name = prompt('Rename instance:', state.name);
  if (name) call('/api/instance/rename?name=' + encodeURIComponent(name));
};
$('b-default').onclick = () => call('/api/instance/default');
$('b-close').onclick = async () => {
  if (!confirm('Close "' + state.name + '"? Its devices move to the default instance. Unsaved, it is gone for good.')) return;
  const j = await call('/api/instance/close');
  if (j.id) choose(j.id);
};
$('b-save').onclick = async () => {
  const j = await call('/api/library/save');
  if (j.name) msg('Saved on this host as "' + j.name + '".', 'ok');
};
$('b-download').onclick = () => { location.href = withInst('/api/instance/download'); };
$('f-zip').onchange = async (e) => {
  const f = takeFile(e.target);
  if (!f) return;
  const j = await post('/api/instance/upload', f);
  if (j.id) { msg('Opened "' + f.name + '".', 'ok'); choose(j.id); }
};
$('f-photo').onchange = (e) => upload('/api/photo', e.target);
$('f-content').onchange = (e) => upload('/api/content', e.target);
$('b-markers').onclick = () => call('/api/set?mode=markers');
$('b-rotate').onclick = () => call('/api/rotate');
$('b-test').onclick = () => call('/api/set?test=1');
$('b-fill').onclick = () => call('/api/set?fit=cover');
$('b-fit').onclick = () => call('/api/set?fit=contain');

// one listener per table, so rows can be redrawn freely
$('tabs').onclick = (e) => { const t = e.target.closest('[data-id]'); if (t) choose(t.dataset.id); };
$('devs').onchange = (e) => {
  const el = e.target.closest('select[data-dev]');
  if (el) post('/api/move?id=' + encodeURIComponent(el.dataset.dev) + '&inst=' + encodeURIComponent(el.value));
};
$('devs').onclick = (e) => {
  const el = e.target.closest('button[data-forget]');
  if (el && confirm('Forget device #' + el.dataset.n + '? It gets a new number when it reconnects.'))
    post('/api/forget?id=' + encodeURIComponent(el.dataset.forget));
};
$('lib').onclick = async (e) => {
  const open = e.target.closest('button[data-open]');
  const del = e.target.closest('button[data-del]');
  if (open) {
    const j = await post('/api/library/open?name=' + encodeURIComponent(open.dataset.open));
    if (j.id) { msg('Opened "' + open.dataset.open + '".', 'ok'); choose(j.id); }
  } else if (del && confirm('Delete the saved instance "' + del.dataset.del + '" from this host?')) {
    post('/api/library/delete?name=' + encodeURIComponent(del.dataset.del));
  }
};

function ua(s) {
  const m = s.match(/(iPhone|iPad|iPod)[^;)]*;[^)]*OS ([\d_]+)/) || s.match(/(Android [\d.]+)/);
  return m ? (m[2] ? m[1] + ' iOS ' + m[2].replace(/_/g, '.') : m[1]) : s.slice(0, 40);
}

let editing = false;  // don't redraw a dropdown the user has open
document.addEventListener('focusin', (e) => { editing = e.target.tagName === 'SELECT'; });
document.addEventListener('focusout', () => { editing = false; });

async function refresh() {
  const s = await (await fetch('/api/state?inst=' + encodeURIComponent(cur))).json();
  state = s;
  if (s.id !== cur) { cur = s.id; localStorage.setItem('ibb_admin_inst', cur); }

  $('tabs').innerHTML = s.instances.map(i => `<button class="tab${i.id === cur ? ' on' : ''}" data-id="${esc(i.id)}"${i.id === cur ? ' aria-current="true"' : ''}>${i.default ? '<span class=star title="default">&#9733;</span> ' : ''}${esc(i.name)}<span class=count>${esc(i.online)}/${esc(i.devices)} online</span></button>`).join('');
  $('b-default').disabled = s.instances.some(i => i.id === cur && i.default);
  $('b-close').disabled = s.instances.length < 2;
  $('b-fill').classList.toggle('on', s.fit === 'cover');
  $('b-fit').classList.toggle('on', s.fit === 'contain');
  $('b-markers').classList.toggle('on', s.mode === 'markers');

  $('summary').textContent = s.name + ' · mode: ' + s.mode + ' · content: ' + s.content + ' · ' + (s.fit === 'cover' ? 'fill' : 'fit') + (s.quarter_turns ? ' · rotated ' + s.quarter_turns * 90 + '°' : '');

  if (!editing) {
    const opts = s.instances.map(i => `<option value="${esc(i.id)}"${i.id === cur ? ' selected' : ''}>${esc(i.name)}</option>`).join('');
    $('devs').innerHTML = s.devices.length ? s.devices.map(d => `<tr>
      <td class=num>#${esc(d.n)}</td>
      <td>${d.w ? esc(d.w + '×' + d.h + ' @' + d.dpr + 'x') : '<span class=dim>not seen yet</span>'}</td>
      <td>${d.online ? '<span class="pill ok">online</span>' : '<span class="pill bad">offline</span>'}${d.calibrated ? '<span class="pill ok">placed</span>' : '<span class="pill dim">not placed</span>'}</td>
      <td>${d.rms_px == null ? '' : esc(d.rms_px) + ' px'}</td>
      <td class=dim>${esc(ua(d.ua))}</td>
      <td><select data-dev="${esc(d.id)}" aria-label="Instance for device #${esc(d.n)}">${opts}</select></td>
      <td><button class="btn danger small" data-forget="${esc(d.id)}" data-n="${esc(d.n)}">forget</button></td></tr>`).join('')
      : '<tr><td colspan=7 class=dim>No devices in this instance yet.</td></tr>';
  }

  const key = s.id + ':' + s.show_ver;
  if (key !== lastImg) {
    lastImg = key;
    const v = encodeURIComponent(key);
    $('imgs').innerHTML = (s.has_layout ? `<img class=dbg alt="Layout preview" src="${esc(withInst('/preview.png') + '&v=' + v)}">` : '') +
      (s.has_debug ? `<img class=dbg alt="Detected markers" src="${esc(withInst('/debug.jpg') + '&v=' + v)}">` : '') ||
      '<p class="note">Not calibrated yet.</p>';
  }

  const lib = await (await fetch('/api/library')).json();
  $('lib').innerHTML = lib.length ? lib.map(x => `<tr><td>${esc(x.name)}</td>
    <td class=dim>${esc(new Date(x.saved * 1000).toLocaleString())} · ${esc(Math.round(x.size / 1024))} KB</td>
    <td><button class="btn small" data-open="${esc(x.name)}">open</button> <button class="btn danger small" data-del="${esc(x.name)}">delete</button></td></tr>`).join('')
    : '<tr><td class=dim>Nothing saved on this host yet.</td></tr>';
}
refresh();
setInterval(refresh, 2000);
