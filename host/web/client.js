/* iBillboard display client.
 * Deliberately ES3-era JavaScript so it runs on Mobile Safari 3.1.3 (iPhone 3G)
 * through current iOS/Android: no bind, no JSON guarantee, no classList,
 * no WebSocket (XHR long-polling instead). */
(function () {
  var img = document.getElementById('f');
  var st = document.getElementById('s');
  var id = loadId(), key = '', num = 0, W = 0, H = 0, DPR = 1, gen = 0, statusOn = true;
  var pageVer = '';
  /* Report script errors to the host's log: old devices have no console to look at. */
  var errsSent = 0;
  window.onerror = function (m, u, line) {
    if (errsSent++ < 5) get('/api/log?id=' + (id || '') + '&m=' + encodeURIComponent(String(m).slice(0, 200) + ' @' + line), function () {});
  };

  function loadId() {
    try { if (window.localStorage && localStorage.getItem('ibb_id')) return localStorage.getItem('ibb_id'); } catch (e) {}
    var m = document.cookie.match(/(?:^|; )ibb_id=([0-9a-f]{8})/);
    return m ? m[1] : '';
  }
  function saveId(v) {
    try { if (window.localStorage) localStorage.setItem('ibb_id', v); } catch (e) {}
    document.cookie = 'ibb_id=' + v + '; expires=Fri, 31 Dec 2037 23:59:59 GMT; path=/';
  }
  function parse(t) {
    if (window.JSON && JSON.parse) return JSON.parse(t);
    return eval('(' + t + ')'); /* only ever our own LAN host */
  }
  function status(t) { st.innerHTML = t; st.style.display = statusOn ? 'block' : 'none'; }

  function get(url, cb) {
    var x = new XMLHttpRequest(), done = false;
    x.onreadystatechange = function () {
      if (x.readyState !== 4 || done) return;
      done = true;
      var r = null;
      if (x.status === 200) { try { r = parse(x.responseText); } catch (e) { r = null; } }
      cb(r);
    };
    x.open('GET', url + (url.indexOf('?') < 0 ? '?' : '&') + '_=' + (new Date()).getTime(), true);
    x.send(null);
  }

  function standalone() {
    if (window.navigator.standalone) return true;
    try { return !!(window.matchMedia && (matchMedia('(display-mode: standalone)').matches || matchMedia('(display-mode: fullscreen)').matches)); } catch (e) { return false; }
  }
  /* Height of 100vh: in an iOS Home Screen app this is the real screen height,
   * while innerHeight can come up short by the status bar / home indicator,
   * which left a black strip along the bottom (iPhone 7, 15 Pro). 0 where vh is unsupported. */
  var probe = null;
  function vh() {
    if (!probe) {
      probe = document.createElement('div');
      probe.style.cssText = 'position:absolute;left:0;top:0;width:1px;height:100vh;visibility:hidden;pointer-events:none;';
      document.body.appendChild(probe);
    }
    return probe.offsetHeight || 0;
  }
  function measure() {
    W = window.innerWidth; H = window.innerHeight; DPR = window.devicePixelRatio || 1;
    if (standalone()) {
      var full = vh(), lng = Math.max(screen.width || 0, screen.height || 0);
      if (full > H && full - H <= 120 && (!lng || full <= lng)) H = full;
    }
    document.body.style.height = H + 'px';
  }

  function hello() {
    var g = ++gen;
    measure();
    status('iBillboard: connecting&hellip; ' + W + '&times;' + H + ' @' + DPR + 'x');
    get('/api/hello?id=' + id + '&w=' + W + '&h=' + H + '&dpr=' + DPR + '&cap=' + (INLINE ? 'v' : 'j') + NATIVE_INFO, function (r) {
      if (g !== gen) return;
      if (!r || !r.id) { setTimeout(function () { if (g === gen) hello(); }, 2000); return; }
      /* the host has a newer version of this page: load it */
      if (r.cv) { if (pageVer && pageVer !== r.cv) { location.reload(); return; } pageVer = r.cv; }
      id = r.id; num = r.n; saveId(id);
      key = '';
      poll(g);
    });
  }

  function poll(g) {
    get('/api/poll?id=' + id + '&k=' + encodeURIComponent(key) + '&l=' + level.toFixed(3), function (r) {
      if (g !== gen) return;
      if (!r) { status('iBillboard #' + num + ': host unreachable, retrying&hellip;'); setTimeout(function () { if (g === gen) hello(); }, 2000); return; }
      if (r.unknown) { hello(); return; }
      if (r.bye) { if (!hidden()) hello(); return; }
      if (r.cv && pageVer && r.cv !== pageVer) { location.reload(); return; }
      if (typeof r.l === 'number' && !drag && Math.abs(r.l - level) > 0.004) setLevel(r.l, false);
      if (r.k !== key) {
        key = r.k;
        if (!r.video || !V || V.mp4 !== r.video.mp4) show(r.url, g); /* still, or a video's first frame */
        if (r.video) video(r.video); else stopVideo();
        if (r.live) startLive(r.live); else stopLive();
      }
      poll(g);
    });
  }

  var shown = null;
  function show(url, g) {
    var pre = shown = new Image();
    pre.onload = function () {
      if (g !== gen) return;
      img.style.width = W + 'px';
      img.style.height = H + 'px';
      img.src = url;
      statusOn = false; /* never cover the marker; tap to toggle info */
      status('iBillboard #' + num + ' &middot; ' + W + '&times;' + H + ' @' + DPR + 'x');
    };
    pre.src = url;
  }

  /* Screen mirroring: ask for the next frame as soon as the last one is on screen, so each
   * device runs as fast as it can decode and never builds up a backlog. */
  var live = null;
  function startLive(base) {
    if (live && live.base === base) return;
    stopLive();
    live = { base: base, n: 0, shown: 0, errs: 0, pre: {} };
    liveNext(live);
    liveNext(live); /* two requests in flight: the next frame travels while this one shows */
  }
  function stopLive() { live = null; }
  function liveNext(L) {
    if (live !== L) return;
    var n = ++L.n, pre = new Image(), done = false, t0 = (new Date()).getTime();
    L.pre[n] = pre; /* keep it referenced, or older WebKit may collect it before it loads */
    function next(wait) {
      if (done) return;
      done = true;
      delete L.pre[n];
      if (live === L) setTimeout(function () { liveNext(L); }, wait);
    }
    pre.onload = function () {
      if (live !== L) return;
      L.errs = 0;
      L.took = (new Date()).getTime() - t0;
      if (n > L.shown) { /* skip a frame that arrives after a newer one */
        L.shown = n;
        img.style.width = W + 'px';
        img.style.height = H + 'px';
        img.src = pre.src;
      }
      next(0);
    };
    pre.onerror = function () { L.errs++; L.took = -((new Date()).getTime() - t0); next(L.errs > 5 ? 1000 : 100); };
    setTimeout(function () { next(0); }, 15000); /* watchdog: a request that never finishes */
    pre.src = L.base + n + '.jpg' + (L.took !== undefined ? '?t=' + L.took : ''); /* how long the last one took, for the host's log */
  }

  function onResize() {
    setTimeout(function () {
      var w = window.innerWidth, h = window.innerHeight;
      if (w !== W || h !== H) hello();
    }, 400);
  }

  /* Keep the screen on as best a web page can:
   *  - Screen Wake Lock API (iOS 16.4+ Safari, 18.4+ home-screen apps; Chrome 84+).
   *  - Otherwise, on iOS 10+ / modern Android: a tiny muted inline video looping
   *    in the background (playing video holds off auto-lock).
   *  - iOS 3-9 cannot play inline video on iPhone, so there it is up to
   *    Settings > General > Auto-Lock > Never. */
  var lock = null, vid = null;
  function wakeLock() {
    var wl = navigator.wakeLock;
    if (!wl || lock) return;
    try {
      wl.request('screen').then(function (l) {
        lock = l;
        l.addEventListener('release', function () { lock = null; });
      }, function () {});
    } catch (e) {}
  }
  function wakeVideo() {
    if (!vid) {
      var v = document.createElement('video');
      if (!('playsInline' in v)) return; /* pre-iOS 10: would go fullscreen */
      v.setAttribute('muted', '');
      v.setAttribute('playsinline', '');
      v.setAttribute('webkit-playsinline', '');
      v.setAttribute('loop', '');
      v.muted = true; v.playsInline = true; v.loop = true;
      v.style.cssText = 'position:absolute;left:0;top:0;width:1px;height:1px;opacity:0.01;pointer-events:none;';
      v.src = '/wake.mp4';
      document.body.appendChild(v);
      vid = v;
    }
    if (vid.paused) {
      try { var p = vid.play(); if (p && p['catch']) p['catch'](function () {}); } catch (e) {}
    }
  }
  function keepAwake() { wakeLock(); wakeVideo(); awakeHint(); }
  /* Most iOS versions only allow either method after a tap, so say so until one is running. */
  var hint = document.getElementById('w');
  function canKeepAwake() { return !!navigator.wakeLock || 'playsInline' in document.createElement('video'); }
  function awake() { return !!lock || !!(vid && !vid.paused && vid.currentTime > 0); }
  function awakeHint() {
    if (!hint) return;
    var t = needTap || (canKeepAwake() && !awake() ? 'Tap once to keep the screen awake' : '');
    if (t && hint.innerHTML !== t) hint.innerHTML = t;
    hint.style.display = t && !hidden() ? 'block' : 'none';
  }
  setInterval(awakeHint, 2000);
  if (document.addEventListener) {
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) keepAwake();
    }, false);
  }
  setInterval(keepAwake, 30000); /* re-arm if the OS dropped it */

  /* On an iPad in Safari, a tap can take the page fullscreen (hides Safari's bars and the
   * status bar). iPhones don't allow this for web pages; there a Home Screen app is the closest. */
  function goFullscreen() {
    var d = document, el = d.documentElement;
    if (standalone() || d.fullscreenElement || d.webkitFullscreenElement) return;
    if (!(d.fullscreenEnabled || d.webkitFullscreenEnabled)) return;
    try {
      var p = el.requestFullscreen ? el.requestFullscreen() : el.webkitRequestFullscreen();
      if (p && p['catch']) p['catch'](function () {});
    } catch (e) {}
  }

  /* Tell the host right away when this display goes away or comes back,
   * so the admin page shows it offline/online without waiting for a timeout. */
  function hidden() { return !!(document.hidden || document.webkitHidden); }
  function bye() {
    if (!id) return;
    gen++; /* stop the poll loop */
    try {
      var x = new XMLHttpRequest();
      x.open('GET', '/api/bye?id=' + id + '&_=' + (new Date()).getTime(), false);
      x.send(null);
    } catch (e) {}
  }
  function back() { hello(); }
  function onVisibility() { if (hidden()) bye(); else back(); }
  window.ibbBye = bye;   /* called by the native app when it goes to the background */
  window.ibbBack = back; /* ...and when it comes back */
  if (window.addEventListener) {
    window.addEventListener('pagehide', bye, false);
    window.addEventListener('pageshow', function (e) { if (e && e.persisted) back(); }, false);
    document.addEventListener('visibilitychange', onVisibility, false);
    document.addEventListener('webkitvisibilitychange', onVisibility, false);
  }

  /* ---- brightness ----
   * Each screen has a level the host keeps (0.05..1). In the app on iOS 5+ it sets the real
   * backlight; otherwise a black layer dims the picture. Drag up/down along the right edge
   * to change it on the device; the admin page's slider follows, and the other way round. */
  var NATIVE_INFO = (function () {
    var m = location.search.match(/[?&]model=([A-Za-z]+[0-9]+,[0-9]+)/);
    return (/[?&]bl=1/.test(location.search) ? '&bl=1' : '') + (m ? '&model=' + encodeURIComponent(m[1]) : '');
  })();
  var BACKLIGHT = NATIVE_INFO.indexOf('bl=1') >= 0;
  var level = 1, drag = null, bridge = null, barTimer = null, sentAt = 0, sendTimer = null;
  var dim = document.getElementById('dim'), bar = document.getElementById('b'), barFill = document.getElementById('bf');
  function toApp(url) { /* ask the app via a hidden iframe it intercepts */
    if (!bridge) {
      bridge = document.createElement('iframe');
      bridge.style.cssText = 'position:absolute;width:1px;height:1px;left:-10px;top:-10px;border:0;visibility:hidden;';
      document.body.appendChild(bridge);
    }
    bridge.src = url;
  }
  function setLevel(v, report) {
    level = Math.max(0.05, Math.min(1, v));
    if (BACKLIGHT) toApp('ibb://brightness?v=' + level.toFixed(3));
    else { dim.style.opacity = (1 - level).toFixed(3); dim.style.display = level < 0.999 ? 'block' : 'none'; }
    barFill.style.height = Math.round(level * 100) + '%';
    if (report) sendLevel();
  }
  function sendLevel() { /* at most ~4 per second while dragging, plus the final value */
    var now = (new Date()).getTime();
    if (sendTimer) { clearTimeout(sendTimer); sendTimer = null; }
    if (now - sentAt < 250) { sendTimer = setTimeout(sendLevel, 250 - (now - sentAt)); return; }
    sentAt = now;
    if (id) get('/api/level?id=' + id + '&v=' + level.toFixed(3), function () {});
  }
  function showBar(on) {
    if (barTimer) { clearTimeout(barTimer); barTimer = null; }
    if (on) bar.style.display = 'block';
    else barTimer = setTimeout(function () { bar.style.display = 'none'; }, 1200);
  }
  function touchXY(e) { var t = e.touches && e.touches[0] || e.changedTouches && e.changedTouches[0]; return t ? [t.pageX, t.pageY] : null; }
  document.ontouchstart = function (e) {
    var p = touchXY(e || window.event);
    if (p && p[0] > W - Math.max(44, W * 0.12)) { drag = { y: p[1], l: level, moved: false }; barFill.style.height = Math.round(level * 100) + '%'; showBar(true); }
  };
  document.ontouchmove = function (e) {
    e = e || window.event;
    if (e && e.preventDefault) e.preventDefault();
    var p = drag && touchXY(e);
    if (p) { drag.moved = true; setLevel(drag.l + (drag.y - p[1]) / (H * 0.7), true); }
    return false;
  };

  /* ---- video ----
   * Every device plays its own clip, positioned by the host's clock: at host time T the
   * clip is at ((T - start) / 1000) mod dur seconds. Small drift is fixed by nudging the
   * playback rate, big drift by seeking. Safari on iPhones before iOS 10 can only play
   * video fullscreen, so those show a JPEG flipbook instead (the native app and iPads can). */
  var UA = navigator.userAgent;
  var NATIVE = /[?&]native=1/.test(location.search);
  var INLINE = (function () {
    var v = document.createElement('video');
    if (!v.canPlayType || !v.canPlayType('video/mp4')) return false;
    if (NATIVE || /iPad/.test(UA) || !/iPhone|iPod/.test(UA)) return true;
    return 'playsInline' in v;
  })();
  var V = null, vel = null, aud = null, vtimer = null, flipTimer = null, flipIdx = -1, vgen = 0;
  var clockOff = 0, clockAt = 0, needTap = '';

  function hostNow() { return (new Date()).getTime() + clockOff; }
  function syncClock() { /* keep the sample with the shortest round trip */
    var best = 1e9, n = 0;
    function one() {
      var t0 = (new Date()).getTime();
      get('/api/time', function (r) {
        var t1 = (new Date()).getTime();
        if (r && r.t && t1 - t0 < best) { best = t1 - t0; clockOff = r.t + (t1 - t0) / 2 - t1; }
        if (++n < 6) one();
      });
    }
    clockAt = (new Date()).getTime();
    one();
  }
  function wanted(v) { /* where the clip should be now, in seconds; -1 before it starts */
    var t = hostNow();
    if (t < v.start) return -1;
    return ((t - v.start) / 1000) % v.dur;
  }
  function setRate(el, r) { try { if (el.playbackRate !== r) el.playbackRate = r; } catch (e) {} }
  function playEl(el) { try { var p = el.play(); if (p && p['catch']) p['catch'](function () {}); } catch (e) {} }
  function follow(el, v, seekAt) { /* keep a media element in step with the host clock */
    var want = wanted(v);
    if (want < 0) { if (!el.paused) el.pause(); return; }
    if (el.paused) { try { el.currentTime = want; } catch (e) {} playEl(el); return; }
    var drift = el.currentTime - want;
    if (drift > v.dur / 2) drift -= v.dur;
    if (drift < -v.dur / 2) drift += v.dur;
    if (drift > seekAt || drift < -seekAt) { try { el.currentTime = (want + 0.1) % v.dur; } catch (e) {} setRate(el, 1); }
    else if (drift > 0.03 || drift < -0.03) setRate(el, 1 - Math.max(-0.08, Math.min(0.08, drift)));
    else setRate(el, 1);
  }
  function media(tag) {
    var el = document.createElement(tag);
    el.setAttribute('preload', 'auto');
    el.setAttribute('loop', '');
    el.loop = true;
    return el;
  }

  function video(v) {
    if ((new Date()).getTime() - clockAt > 60000) syncClock();
    var same = V && V.mp4 === v.mp4 && V.start === v.start;
    if (!same) {
      stopVideo(true);
      V = v; vgen++;
      if (INLINE) {
        vel = media('video');
        vel.muted = true;
        vel.setAttribute('muted', '');
        vel.setAttribute('playsinline', '');
        vel.setAttribute('webkit-playsinline', '');
        vel.style.cssText = 'position:absolute;z-index:2;left:0;top:0;width:' + W + 'px;height:' + H + 'px;visibility:hidden;object-fit:fill;background:#000;';
        vel.src = v.mp4;
        document.body.insertBefore(vel, st);
        if (vel.load) vel.load();
      } else if (v.jpg) {
        flipIdx = -1;
        flip(vgen);
      }
      vtimer = setInterval(vtick, 400);
    }
    V = v;
    sound(v);
    vtick();
  }
  function stopVideo(keepSound) {
    if (vtimer) { clearInterval(vtimer); vtimer = null; }
    if (flipTimer) { clearTimeout(flipTimer); flipTimer = null; }
    if (vel) { try { vel.pause(); } catch (e) {} vel.removeAttribute('src'); if (vel.load) vel.load(); vel.parentNode.removeChild(vel); vel = null; }
    if (!keepSound) sound(null);
    V = null; vgen++;
    needTap = '';
  }
  function vtick() {
    if (!V) return;
    if (vel) {
      follow(vel, V, 0.25);
      if (!vel.paused && vel.currentTime > 0) vel.style.visibility = 'visible';
    }
    if (aud) follow(aud, V, 0.35);
    needTap = (aud && aud.paused && wanted(V) >= 0) ? 'Tap for sound' :
              (vel && vel.paused && wanted(V) >= 0) ? 'Tap to start the video' : '';
    awakeHint();
  }
  function flip(g) { /* flipbook: show the frame for now, then the next */
    if (!V || g !== vgen) return;
    var want = wanted(V);
    var idx = want < 0 ? 0 : Math.floor(want * V.jfps) % V.jn;
    if (idx === flipIdx) { flipTimer = setTimeout(function () { flip(g); }, 40); return; }
    var p = new Image();
    p.onload = function () { if (g !== vgen) return; img.src = p.src; flipIdx = idx; flip(g); };
    p.onerror = function () { if (g === vgen) flipTimer = setTimeout(function () { flip(g); }, 500); };
    p.src = V.jpg + idx + '.jpg';
  }
  function sound(v) {
    if (v && v.sound && v.audio) {
      if (!aud) { aud = media('audio'); document.body.appendChild(aud); }
      if (aud.getAttribute('src') !== v.audio) { aud.src = v.audio; if (aud.load) aud.load(); }
    } else if (aud) {
      try { aud.pause(); } catch (e) {}
      aud.removeAttribute('src');
      if (aud.load) aud.load();
      aud.parentNode.removeChild(aud);
      aud = null;
    }
  }
  function tapPlay() { /* a tap lets playback with sound start */
    if (aud && aud.paused) playEl(aud);
    if (vel && vel.paused) playEl(vel);
  }
  syncClock();

  window.onresize = onResize;
  window.onorientationchange = onResize;
  /* iOS doesn't always send click to the document for a tap on a plain page, so also use touchend;
   * both count as a tap that may start playback / wake lock / fullscreen. */
  var lastTap = 0;
  function tap() {
    var now = (new Date()).getTime();
    if (drag) { var moved = drag.moved; drag = null; showBar(false); if (moved) { sendLevel(); lastTap = now; return; } }
    if (now - lastTap < 500) return;
    lastTap = now;
    statusOn = !statusOn; st.style.display = statusOn ? 'block' : 'none';
    keepAwake();
    tapPlay();
    goFullscreen();
  }
  document.onclick = tap;
  document.ontouchend = tap;
  hello();
  keepAwake();
})();
