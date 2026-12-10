/* iBillboard admin page.
 * ES5 only (no arrow functions, template strings, fetch or promises) so it also runs
 * in Safari 5.1 on iOS 5. iOS 5 can't pick files, so uploads need iOS 6 or later. */
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function enc(v) { return encodeURIComponent(v); }
  function up(el, attr) { /* closest ancestor (or self) that has attr */
    while (el && el.nodeType === 1) {
      if (el.getAttribute(attr) !== null) return el;
      el = el.parentNode;
    }
    return null;
  }
  function store(k, v) {
    try {
      if (v === undefined) return localStorage.getItem(k);
      localStorage.setItem(k, v);
    } catch (e) {}
    return null;
  }

  $('url').innerHTML = esc(location.protocol + '//' + location.host + '/');
  function msg(t, cls) { $('msg').className = t ? 'show ' + (cls || '') : ''; $('msg').innerHTML = esc(t); }

  var cur = store('ibb_admin_inst') || '';
  var state = null, lastImg = '', editing = false;
  function choose(id) { cur = id; store('ibb_admin_inst', id); lastImg = ''; refresh(); }
  function withInst(url) { return url + (url.indexOf('?') < 0 ? '?' : '&') + 'inst=' + enc(cur); }

  function req(method, url, body, cb) {
    var x = new XMLHttpRequest();
    x.open(method, url, true);
    if (method === 'POST') x.setRequestHeader('X-IBB', '1');
    x.onreadystatechange = function () {
      if (x.readyState !== 4) return;
      var j;
      try { j = JSON.parse(x.responseText); } catch (e) { j = { error: 'HTTP ' + x.status }; }
      if (cb) cb(j);
    };
    x.send(body || null);
  }
  function post(url, body, cb) {
    req('POST', url, body, function (j) {
      if (j && j.error) msg(j.error, 'bad');
      refresh();
      if (cb) cb(j || {});
    });
  }
  function call(url, body, cb) { post(withInst(url), body, cb); }
  function on(id, ev, fn) { $(id)['on' + ev] = fn; }

  function takeFile(input) {
    var f = input.files && input.files[0];
    input.value = '';
    return f;
  }
  function upload(url, input) {
    var f = takeFile(input);
    if (!f) return;
    msg('Uploading ' + Math.round(f.size / 1024) + ' KB…');
    call(url, f, function (j) {
      if (j.error) return;
      if (url === '/api/photo') {
        var nums = function (a) { return a.map(function (n) { return '#' + n; }).join(' '); };
        var t = 'Found ' + j.found.length + ' device(s): ' + nums(j.found);
        if (j.missing.length) t += ' — NOT found: ' + nums(j.missing);
        if (j.unregistered.length) t += ' — markers from devices not in this instance: ' + j.unregistered.join(' ');
        msg(t, j.missing.length ? 'bad' : 'ok');
      } else msg('Content updated.', 'ok');
    });
  }

  /* collapsible panels: remember which are open */
  var panels = document.querySelectorAll('[data-fold]');
  function setOpen(p, open) {
    p.className = 'panel' + (open ? ' open' : '');
    p.getElementsByTagName('button')[0].setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  for (var i = 0; i < panels.length; i++) {
    (function (p) {
      var key = 'ibb_fold_' + p.getAttribute('data-fold');
      var saved = store(key);
      setOpen(p, saved === null ? p.getAttribute('data-open') === '1' : saved === '1');
      p.getElementsByTagName('button')[0].onclick = function () {
        var open = p.className.indexOf('open') < 0;
        setOpen(p, open);
        store(key, open ? '1' : '0');
      };
    })(panels[i]);
  }

  function newInstance() {
    var name = prompt('Name for the new instance:', 'Instance ' + (state.instances.length + 1));
    if (name === null) return;
    var take = state.devices.length && confirm('Move the ' + state.devices.length + ' device(s) in "' + state.name + '" to the new instance?');
    post('/api/instance/new?name=' + enc(name) + (take ? '&take=' + enc(cur) : ''), null, function (j) {
      if (j.id) choose(j.id);
    });
  }
  on('b-new', 'click', newInstance);
  on('b-rename', 'click', function () {
    var name = prompt('Rename instance:', state.name);
    if (name) call('/api/instance/rename?name=' + enc(name));
  });
  on('b-default', 'click', function () { call('/api/instance/default'); });
  on('b-close', 'click', function () {
    if (!confirm('Close "' + state.name + '"? Its devices move to the default instance. Unsaved, it is gone for good.')) return;
    call('/api/instance/close', null, function (j) { if (j.id) choose(j.id); });
  });
  on('b-save', 'click', function () {
    call('/api/library/save', null, function (j) { if (j.name) msg('Saved on this host as "' + j.name + '".', 'ok'); });
  });
  on('b-download', 'click', function () { location.href = withInst('/api/instance/download'); });
  on('f-zip', 'change', function () {
    var f = takeFile(this);
    if (!f) return;
    post('/api/instance/upload', f, function (j) {
      if (j.id) { msg('Opened "' + f.name + '".', 'ok'); choose(j.id); }
    });
  });
  on('f-photo', 'change', function () { upload('/api/photo', this); });
  on('f-content', 'change', function () { upload('/api/content', this); });
  on('b-markers', 'click', function () { call('/api/set?mode=markers'); });
  on('b-rotate', 'click', function () { call('/api/rotate'); });
  on('b-test', 'click', function () { call('/api/set?test=1'); });
  on('b-fill', 'click', function () { call('/api/set?fit=cover'); });
  on('b-fit', 'click', function () { call('/api/set?fit=contain'); });

  /* one listener per list, so rows can be redrawn freely */
  on('tabs', 'click', function (e) {
    var t = up(e.target, 'data-id');
    if (!t) return;
    var id = t.getAttribute('data-id');
    if (id === 'new') newInstance(); else choose(id);
  });
  on('devs', 'change', function (e) {
    var el = up(e.target, 'data-dev');
    if (el) post('/api/move?id=' + enc(el.getAttribute('data-dev')) + '&inst=' + enc(el.value));
  });
  on('devs', 'click', function (e) {
    var el = up(e.target, 'data-forget');
    if (el && confirm('Forget device #' + el.getAttribute('data-n') + '? It gets a new number when it reconnects.'))
      post('/api/forget?id=' + enc(el.getAttribute('data-forget')));
  });
  on('lib', 'click', function (e) {
    var open = up(e.target, 'data-open'), del = up(e.target, 'data-del');
    if (open) {
      var name = open.getAttribute('data-open');
      post('/api/library/open?name=' + enc(name), null, function (j) {
        if (j.id) { msg('Opened "' + name + '".', 'ok'); choose(j.id); }
      });
    } else if (del && confirm('Delete the saved instance "' + del.getAttribute('data-del') + '" from this host?')) {
      post('/api/library/delete?name=' + enc(del.getAttribute('data-del')));
    }
  });
  /* don't redraw a dropdown the user has open */
  document.addEventListener('focus', function (e) { editing = e.target.tagName === 'SELECT'; }, true);
  document.addEventListener('blur', function () { editing = false; }, true);

  function ua(s) {
    var m = s.match(/(iPhone|iPad|iPod)[^;)]*;[^)]*OS ([\d_]+)/) || s.match(/(Android [\d.]+)/);
    return m ? (m[2] ? m[1] + ' iOS ' + m[2].replace(/_/g, '.') : m[1]) : s.slice(0, 40);
  }
  function toggle(id, cls, yes) {
    var el = $(id), has = (' ' + el.className + ' ').indexOf(' ' + cls + ' ') >= 0;
    if (yes && !has) el.className += ' ' + cls;
    if (!yes && has) el.className = (' ' + el.className + ' ').replace(' ' + cls + ' ', ' ').replace(/^ | $/g, '');
  }

  function render(s) {
    state = s;
    if (s.id !== cur) { cur = s.id; store('ibb_admin_inst', cur); }
    var isDefault = false, i;
    for (i = 0; i < s.instances.length; i++) if (s.instances[i].id === cur) isDefault = s.instances[i]['default'];

    $('tabs').innerHTML = s.instances.map(function (x) {
      var on = x.id === cur;
      return '<button class="tab' + (on ? ' on' : '') + '" data-id="' + esc(x.id) + '">' +
        (x['default'] ? '<span class="star" title="New devices join this one">&#9733;</span> ' : '') +
        esc(x.name) + '<span class="count">' + esc(x.online) + '/' + esc(x.devices) + '</span></button>';
    }).join('') + '<button class="tab new" data-id="new" title="New instance">+ new</button>';

    $('b-default').disabled = isDefault;
    $('b-close').disabled = s.instances.length < 2;
    toggle('b-fill', 'on', s.fit === 'cover');
    toggle('b-fit', 'on', s.fit === 'contain');
    toggle('b-markers', 'on', s.mode === 'markers');
    $('summary').innerHTML = esc((s.mode === 'markers' ? 'Showing markers' : 'Showing ' + s.content) +
      (s.quarter_turns ? ' · rotated ' + s.quarter_turns * 90 + '°' : ''));

    var online = 0;
    for (i = 0; i < s.devices.length; i++) if (s.devices[i].online) online++;
    $('devcount').innerHTML = s.devices.length ? esc(online + ' of ' + s.devices.length + ' online') : '';

    if (!editing) {
      var opts = s.instances.map(function (x) {
        return '<option value="' + esc(x.id) + '"' + (x.id === cur ? ' selected' : '') + '>' + esc(x.name) + '</option>';
      }).join('');
      $('devs').innerHTML = s.devices.length ? s.devices.map(function (d) {
        return '<tr><td class="num">#' + esc(d.n) + '</td>' +
          '<td>' + (d.online ? '<span class="pill ok">online</span>' : '<span class="pill bad">offline</span>') +
          (d.calibrated ? '<span class="pill ok">placed</span>' : '<span class="pill dim">not placed</span>') + '</td>' +
          '<td>' + esc(ua(d.ua) || '—') + '<span class="sub">' + (d.w ? esc(d.w + '×' + d.h + ' @' + d.dpr + 'x') : 'not seen yet') + '</span></td>' +
          '<td>' + (d.rms_px == null ? '' : esc(d.rms_px) + ' px') + '</td>' +
          '<td><select data-dev="' + esc(d.id) + '">' + opts + '</select></td>' +
          '<td><button class="btn danger small" data-forget="' + esc(d.id) + '" data-n="' + esc(d.n) + '">forget</button></td></tr>';
      }).join('') : '<tr><td colspan="6" class="dim">No devices in this instance yet. Open the address above on a device.</td></tr>';
    }

    var key = s.id + ':' + s.show_ver;
    if (key !== lastImg) {
      lastImg = key;
      var v = '&v=' + enc(key);
      $('imgs').innerHTML = (s.has_layout ? '<img class="dbg" alt="Layout preview" src="' + esc(withInst('/preview.png') + v) + '">' : '') +
        (s.has_debug ? '<img class="dbg" alt="Detected markers" src="' + esc(withInst('/debug.jpg') + v) + '">' : '') ||
        '<p class="note">Not calibrated yet.</p>';
    }
  }

  function renderLib(lib) {
    $('lib').innerHTML = lib.length ? lib.map(function (x) {
      return '<tr><td>' + esc(x.name) + '<span class="sub">' + esc(new Date(x.saved * 1000).toLocaleString()) + ' · ' + esc(Math.round(x.size / 1024)) + ' KB</span></td>' +
        '<td><button class="btn small" data-open="' + esc(x.name) + '">open</button> ' +
        '<button class="btn danger small" data-del="' + esc(x.name) + '">delete</button></td></tr>';
    }).join('') : '<tr><td class="dim">Nothing saved on this host yet.</td></tr>';
  }

  var busy = false, again = false;
  function refresh() {
    if (busy) { again = true; return; }
    busy = true;
    req('GET', '/api/state?inst=' + enc(cur), null, function (s) {
      busy = false;
      if (s && s.instances) render(s);
      if (again) { again = false; refresh(); }
    });
    req('GET', '/api/library', null, function (lib) { if (lib && lib.map) renderLib(lib); });
  }
  refresh();
  setInterval(refresh, 2000);
})();
