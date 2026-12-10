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
  function hasClass(el, c) { return (' ' + el.className + ' ').indexOf(' ' + c + ' ') >= 0; }
  function setClass(el, c, yes) {
    if (yes && !hasClass(el, c)) el.className = (el.className ? el.className + ' ' : '') + c;
    if (!yes && hasClass(el, c)) el.className = (' ' + el.className + ' ').replace(' ' + c + ' ', ' ').replace(/^ +| +$/g, '');
  }
  function show(id, yes) { setClass($(id), 'hide', !yes); }

  $('url').innerHTML = esc(location.protocol + '//' + location.host + '/');
  function msg(t, cls) { $('msg').className = t ? 'show ' + (cls || '') : ''; $('msg').innerHTML = esc(t); }

  var cur = store('ibb_admin_inst') || '';
  var state = null, lastImg = '', editing = false, soundSig = '';
  function choose(id) { cur = id; store('ibb_admin_inst', id); lastImg = ''; soundSig = ''; refresh(); }
  function withInst(url) { return url + (url.indexOf('?') < 0 ? '?' : '&') + 'inst=' + enc(cur); }

  /* ---- sidebar ---- */
  var navs = $('nav').getElementsByTagName('button');
  function section(name) {
    var i, found = false;
    for (i = 0; i < navs.length; i++) if (navs[i].getAttribute('data-sec') === name) found = true;
    if (!found) name = 'wall';
    for (i = 0; i < navs.length; i++) setClass(navs[i], 'on', navs[i].getAttribute('data-sec') === name);
    var secs = document.querySelectorAll('.sec');
    for (i = 0; i < secs.length; i++) setClass(secs[i], 'on', secs[i].id === 'sec-' + name);
    store('ibb_admin_sec', name);
  }
  $('nav').onclick = function (e) {
    var b = up(e.target, 'data-sec');
    if (b) section(b.getAttribute('data-sec'));
  };
  section(store('ibb_admin_sec') || 'wall');

  /* ---- requests ---- */
  function req(method, url, body, cb, progress) {
    var x = new XMLHttpRequest();
    x.open(method, url, true);
    if (method === 'POST') x.setRequestHeader('X-IBB', '1');
    if (progress && x.upload) x.upload.onprogress = function (e) { if (e.lengthComputable) progress(e.loaded / e.total); };
    x.onreadystatechange = function () {
      if (x.readyState !== 4) return;
      var j;
      try { j = JSON.parse(x.responseText); } catch (e) { j = { error: 'HTTP ' + x.status }; }
      if (cb) cb(j);
    };
    x.send(body || null);
  }
  function post(url, body, cb, progress) {
    req('POST', url, body, function (j) {
      if (j && j.error) msg(j.error, 'bad');
      refresh();
      if (cb) cb(j || {});
    }, progress);
  }
  function call(url, body, cb, progress) { post(withInst(url), body, cb, progress); }
  function on(id, ev, fn) { $(id)['on' + ev] = fn; }

  function takeFile(input) {
    var f = input.files && input.files[0];
    input.value = '';
    return f;
  }
  function size(n) { return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB'; }
  function isVideo(f) { return /^video\//.test(f.type || '') || /\.(mp4|m4v|mov|mkv|webm|avi|ts)$/i.test(f.name || ''); }
  function nums(a) { return a.map(function (n) { return '#' + n; }).join(' '); }

  function upload(url, input) {
    var f = takeFile(input);
    if (!f) return;
    if (url === '/api/content' && isVideo(f)) url = '/api/video';
    msg('Uploading ' + size(f.size) + '…');
    call(url, f, function (j) {
      if (j.error) return;
      if (url === '/api/photo') {
        var t = 'Found ' + j.found.length + ' device(s): ' + nums(j.found);
        if (j.missing.length) t += ' — NOT found: ' + nums(j.missing);
        if (j.unregistered.length) t += ' — markers from devices not in this instance: ' + j.unregistered.join(' ');
        msg(t, j.missing.length ? 'bad' : 'ok');
      } else if (url === '/api/video') {
        msg(j.calibrated ? 'Video uploaded. Preparing a clip for each screen…' : 'Video uploaded. It plays once the wall is calibrated.', 'ok');
      } else msg('Picture updated.', 'ok');
    }, function (p) { msg('Uploading ' + size(f.size) + '… ' + Math.round(p * 100) + '%'); });
  }

  /* ---- wall ---- */
  on('f-photo', 'change', function () { upload('/api/photo', this); });
  on('f-content', 'change', function () { upload('/api/content', this); });
  on('b-markers', 'click', function () { call('/api/set?mode=markers'); });
  on('b-rotate', 'click', function () { call('/api/rotate'); });
  on('b-test', 'click', function () { call('/api/set?test=1'); });
  on('b-fill', 'click', function () { call('/api/set?fit=cover'); });
  on('b-fit', 'click', function () { call('/api/set?fit=contain'); });
  on('b-restart', 'click', function () { call('/api/video/restart'); });

  /* ---- sound ---- */
  function sendSound() {
    var boxes = $('s-devs').getElementsByTagName('input'), devs = [], i;
    for (i = 0; i < boxes.length; i++) if (boxes[i].checked) devs.push(boxes[i].getAttribute('data-sdev'));
    call('/api/sound?host=' + ($('s-host').checked ? '1' : '0') + '&devices=' + enc(devs.join(',')));
  }
  function checkAll(yes) {
    var boxes = $('s-devs').getElementsByTagName('input');
    for (var i = 0; i < boxes.length; i++) boxes[i].checked = yes;
    sendSound();
  }
  on('s-host', 'change', sendSound);
  on('s-devs', 'change', sendSound);
  on('s-all', 'click', function () { checkAll(true); });
  on('s-clear', 'click', function () { checkAll(false); });

  /* ---- devices ---- */
  on('devs', 'change', function (e) {
    var el = up(e.target, 'data-dev');
    if (el) post('/api/move?id=' + enc(el.getAttribute('data-dev')) + '&inst=' + enc(el.value));
  });
  on('devs', 'click', function (e) {
    var el = up(e.target, 'data-forget');
    if (el && confirm('Forget device #' + el.getAttribute('data-n') + '? It gets a new number when it reconnects.'))
      post('/api/forget?id=' + enc(el.getAttribute('data-forget')));
  });
  on('b-forget-all', 'click', function () {
    if (!state.devices.length) return;
    if (confirm('Forget all ' + state.devices.length + ' device(s) in "' + state.name + '"? They get new numbers when they reconnect, and the wall needs a new calibration photo.'))
      call('/api/forget_all');
  });

  /* ---- mirroring ---- */
  var screensLoaded = false;
  function loadScreens() {
    req('GET', '/api/screens', null, function (j) {
      if (!j.screens) return;
      screensLoaded = true;
      var sel = $('m-source'), keep = sel.value;
      sel.innerHTML = '<option value="virtual">New display shaped like the wall</option>' + j.screens.map(function (d) {
        return '<option value="' + esc(d.id) + '">' + (d.builtin ? 'Built-in screen' : d.main ? 'Main screen' : 'Screen ' + esc(d.id)) +
          ' (' + esc(d.w) + '&times;' + esc(d.h) + ')</option>';
      }).join('');
      sel.value = keep;
      if (sel.value !== keep) sel.value = 'virtual';
    });
  }
  on('m-start', 'click', function () {
    $('m-status').innerHTML = esc('Starting (the first time builds the helper, which takes a minute)…');
    call('/api/mirror?source=' + enc($('m-source').value) + '&fps=' + enc($('m-fps').value));
  });
  on('m-stop', 'click', function () { call('/api/mirror?source=stop'); });

  /* ---- brightness ---- */
  on('b-match', 'click', function () { call('/api/set?mode=' + (state.mode === 'match' ? 'show' : 'match')); });
  on('b-guess', 'click', function () {
    call('/api/match', null, function (j) {
      if (j.error) return;
      msg(j.matched ? 'Set ' + j.matched + ' device(s) from their model' + (j.unknown ? '; ' + j.unknown + ' in Safari need setting by hand (only the app reports its model).' : '.')
                    : 'No models known: only devices running the iBillboard app report theirs.', j.matched ? 'ok' : 'bad');
    });
  });
  on('b-reset', 'click', function () { call('/api/match?reset=1'); });
  var levelTimer = null;
  function sendLevel(el) {
    el.nextSibling.innerHTML = el.value + '%';
    if (levelTimer) clearTimeout(levelTimer);
    levelTimer = setTimeout(function () {
      call('/api/level?id=' + enc(el.getAttribute('data-lev')) + '&v=' + (el.value / 100));
    }, 120);
  }
  on('levels', 'change', function (e) { var el = up(e.target, 'data-lev'); if (el) sendLevel(el); });
  $('levels').addEventListener('input', function (e) { var el = up(e.target, 'data-lev'); if (el) sendLevel(el); }, false);
  var levelSig = '', sliding = false;
  function slide(v) { return function () { sliding = v; if (!v) levelSig = ''; }; }
  $('levels').addEventListener('touchstart', slide(true), false);
  $('levels').addEventListener('mousedown', slide(true), false);
  document.addEventListener('touchend', slide(false), false);
  document.addEventListener('mouseup', slide(false), false);

  /* ---- instances & saving ---- */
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
    msg('Saving…');
    call('/api/library/save', null, function (j) { if (j.name) msg('Saved on this host as "' + j.name + '".', 'ok'); });
  });
  on('b-download', 'click', function () { location.href = withInst('/api/instance/download'); });
  on('f-zip', 'change', function () {
    var f = takeFile(this);
    if (!f) return;
    msg('Uploading ' + size(f.size) + '…');
    post('/api/instance/upload', f, function (j) {
      if (j.id) { msg('Opened "' + f.name + '".', 'ok'); choose(j.id); }
    }, function (p) { msg('Uploading ' + size(f.size) + '… ' + Math.round(p * 100) + '%'); });
  });
  on('tabs', 'click', function (e) {
    var t = up(e.target, 'data-id');
    if (!t) return;
    var id = t.getAttribute('data-id');
    if (id === 'new') newInstance(); else choose(id);
  });
  on('lib', 'click', function (e) {
    var open = up(e.target, 'data-open'), del = up(e.target, 'data-del');
    if (open) {
      var name = open.getAttribute('data-open');
      msg('Opening "' + name + '"…');
      post('/api/library/open?name=' + enc(name), null, function (j) {
        if (j.id) { msg('Opened "' + name + '".', 'ok'); choose(j.id); }
      });
    } else if (del && confirm('Delete the saved instance "' + del.getAttribute('data-del') + '" from this host?')) {
      post('/api/library/delete?name=' + enc(del.getAttribute('data-del')));
    }
  });

  /* don't redraw a control the user is using */
  document.addEventListener('focus', function (e) { editing = e.target.tagName === 'SELECT' || e.target.type === 'range'; }, true);
  document.addEventListener('blur', function () { editing = false; }, true);

  function ua(s) {
    var m = s.match(/(iPhone|iPad|iPod)[^;)]*;[^)]*OS ([\d_]+)/) || s.match(/(Android [\d.]+)/);
    return m ? (m[2] ? m[1] + ' iOS ' + m[2].replace(/_/g, '.') : m[1]) : s.slice(0, 40);
  }
  function clock(sec) {
    sec = Math.round(sec);
    var m = Math.floor(sec / 60), s = sec % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  /* ---- drawing ---- */
  function render(s) {
    state = s;
    if (s.id !== cur) { cur = s.id; store('ibb_admin_inst', cur); }
    var isDefault = false, i;
    for (i = 0; i < s.instances.length; i++) if (s.instances[i].id === cur) isDefault = s.instances[i]['default'];

    $('tabs').innerHTML = s.instances.map(function (x) {
      return '<button class="tab' + (x.id === cur ? ' on' : '') + '" data-id="' + esc(x.id) + '">' +
        (x['default'] ? '<span class="star" title="New devices join this one">&#9733;</span> ' : '') +
        esc(x.name) + '<span class="count">' + esc(x.online) + '/' + esc(x.devices) + '</span></button>';
    }).join('') + '<button class="tab new" data-id="new" title="New instance">+ new</button>';

    $('b-default').disabled = isDefault;
    $('b-close').disabled = s.instances.length < 2;
    $('b-forget-all').disabled = !s.devices.length;
    setClass($('b-fill'), 'on', s.fit === 'cover');
    setClass($('b-fit'), 'on', s.fit === 'contain');
    setClass($('b-markers'), 'on', s.mode === 'markers');

    /* content summary and video progress */
    var v = s.video, line;
    if (s.mode === 'markers') line = 'Showing markers';
    else if (!v) line = 'Showing ' + s.content;
    else if (v.error) line = 'Video ' + clock(v.dur) + ' — could not prepare it: ' + v.error;
    else if (v.waiting) line = 'Video ' + clock(v.dur) + ' — plays once the wall is calibrated';
    else if (v.ready) line = 'Playing video ' + clock(v.dur) + (v.audio ? '' : ' (no sound)');
    else line = 'Preparing video ' + clock(v.dur) + '… ' + Math.round((v.progress || 0) * 100) + '%';
    if (s.quarter_turns) line += ' · rotated ' + s.quarter_turns * 90 + '°';
    $('summary').innerHTML = esc(line);
    var preparing = v && !v.ready && !v.error && !v.waiting;
    show('vbar', !!preparing);
    if (preparing) $('vfill').style.width = Math.round((v.progress || 0) * 100) + '%';
    show('b-restart', !!(v && v.ready));

    var online = 0;
    for (i = 0; i < s.devices.length; i++) if (s.devices[i].online) online++;
    $('devcount').innerHTML = s.devices.length ? esc(online + ' of ' + s.devices.length + ' online') : '';
    $('nb-devices').innerHTML = s.devices.length ? esc(online + '/' + s.devices.length) : '';

    if (!editing) {
      var opts = s.instances.map(function (x) {
        return '<option value="' + esc(x.id) + '"' + (x.id === cur ? ' selected' : '') + '>' + esc(x.name) + '</option>';
      }).join('');
      $('devs').innerHTML = s.devices.length ? s.devices.map(function (d) {
        var plays = d.plays === 'j' ? ' · flipbook' : d.plays === 'v' ? ' · video' : '';
        return '<tr><td class="num">#' + esc(d.n) + '</td>' +
          '<td>' + (d.online ? '<span class="pill ok">online</span>' : '<span class="pill bad">offline</span>') +
          (d.calibrated ? '<span class="pill ok">placed</span>' : '<span class="pill dim">not placed</span>') + '</td>' +
          '<td>' + esc(ua(d.ua) || '—') + '<span class="sub">' + (d.w ? esc(d.w + '×' + d.h + ' @' + d.dpr + 'x' + plays) : 'not seen yet') + '</span></td>' +
          '<td>' + (d.rms_px == null ? '' : esc(d.rms_px) + ' px') + '</td>' +
          '<td><select data-dev="' + esc(d.id) + '">' + opts + '</select></td>' +
          '<td><button class="btn danger small" data-forget="' + esc(d.id) + '" data-n="' + esc(d.n) + '">forget</button></td></tr>';
      }).join('') : '<tr><td colspan="6" class="dim">No devices in this instance yet. Open the address above on a device.</td></tr>';
    }

    /* sound: host section, then a checkbox per device */
    var hasSound = !!(v && v.audio);
    show('s-none-note', !hasSound);
    show('s-body', hasSound);
    var picked = {}, n = 0;
    for (i = 0; i < s.sound.devices.length; i++) picked[s.sound.devices[i]] = true;
    $('nb-sound').innerHTML = hasSound ? esc((s.sound.host ? 'host' : '') + (s.sound.host && s.sound.devices.length ? ' + ' : '') +
      (s.sound.devices.length ? s.sound.devices.length + ' dev' : '') || 'off') : '';
    $('s-host').checked = s.sound.host;
    var sig = JSON.stringify([s.id, s.sound.devices, s.devices.map(function (d) { return [d.id, d.n, d.online, d.ua]; })]);
    if (sig !== soundSig && document.activeElement && document.activeElement.getAttribute('data-sdev') === null) {
      soundSig = sig;
      $('s-devs').innerHTML = s.devices.length ? s.devices.map(function (d) {
        if (picked[d.id]) n++;
        return '<label class="check"><input type="checkbox" data-sdev="' + esc(d.id) + '"' + (picked[d.id] ? ' checked' : '') + '> #' +
          esc(d.n) + ' ' + esc(ua(d.ua) || 'device') + (d.online ? '' : ' <span class="dim">(offline)</span>') + '</label>';
      }).join('') : '<p class="note">No devices in this instance yet.</p>';
    }

    /* mirroring */
    if (!screensLoaded && s.mirror_ok) loadScreens();
    var mi = s.mirror;
    setClass($('m-stop'), 'hide', !mi);
    $('m-start').innerHTML = mi ? 'Restart mirroring' : 'Start mirroring';
    $('m-start').disabled = !s.mirror_ok || !s.has_layout;
    $('nb-mirror').innerHTML = mi && mi.here ? 'on' : '';
    $('m-status').innerHTML = esc(!s.mirror_ok ? 'Mirroring needs the host to run on a Mac.'
      : !s.has_layout ? 'Calibrate this wall first: mirroring needs to know its shape.'
      : !mi ? 'Not mirroring.'
      : mi.error ? 'Stopped: ' + mi.error
      : !mi.here ? 'Mirroring to ' + mi.elsewhere + '. Starting here moves it to this wall.'
      : mi.capturing ? 'Mirroring ' + (mi.source === 'virtual' ? 'a ' + mi.size[0] + '×' + mi.size[1] + ' virtual display' : 'a screen') + ' at up to ' + mi.fps + ' fps.'
      : 'Waiting for the first frame…');

    /* brightness rows */
    setClass($('b-match'), 'on', s.mode === 'match');
    var lsig = JSON.stringify([s.id, s.devices.map(function (d) { return [d.id, d.n, d.level, d.online, d.model, d.backlight]; })]);
    if (lsig !== levelSig && !editing && !sliding) {
      levelSig = lsig;
      $('levels').innerHTML = s.devices.length ? s.devices.map(function (d) {
        var pct = Math.round(d.level * 100);
        return '<div class="lrow"><span class="lname">#' + esc(d.n) + ' ' + esc(d.model || ua(d.ua) || 'device') +
          '<span class="sub">' + (d.backlight ? 'real brightness' : 'dims the picture') + (d.online ? '' : ' · offline') + '</span></span>' +
          '<input type="range" min="5" max="100" step="1" value="' + pct + '" data-lev="' + esc(d.id) + '"><span class="lval">' + pct + '%</span></div>';
      }).join('') : '<p class="note">No devices in this instance yet.</p>';
    }

    var key = s.id + ':' + s.show_ver;
    if (key !== lastImg) {
      lastImg = key;
      var q = '&v=' + enc(key);
      $('imgs').innerHTML = (s.has_layout ? '<img class="dbg" alt="Layout preview" src="' + esc(withInst('/preview.png') + q) + '">' : '') +
        (s.has_debug ? '<img class="dbg" alt="Detected markers" src="' + esc(withInst('/debug.jpg') + q) + '">' : '') ||
        '<p class="note">Not calibrated yet.</p>';
    }
  }

  function renderLib(lib) {
    $('lib').innerHTML = lib.length ? lib.map(function (x) {
      return '<tr><td>' + esc(x.name) + '<span class="sub">' + esc(new Date(x.saved * 1000).toLocaleString()) + ' · ' + esc(size(x.size)) + '</span></td>' +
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
  setInterval(refresh, 1500);
})();
