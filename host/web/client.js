/* iBillboard display client.
 * Deliberately ES3-era JavaScript so it runs on Mobile Safari 3.1.3 (iPhone 3G)
 * through current iOS/Android: no bind, no JSON guarantee, no classList,
 * no WebSocket (XHR long-polling instead). */
(function () {
  var img = document.getElementById('f');
  var st = document.getElementById('s');
  var id = loadId(), key = '', num = 0, W = 0, H = 0, DPR = 1, gen = 0, statusOn = true;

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
    get('/api/hello?id=' + id + '&w=' + W + '&h=' + H + '&dpr=' + DPR, function (r) {
      if (g !== gen) return;
      if (!r || !r.id) { setTimeout(function () { if (g === gen) hello(); }, 2000); return; }
      id = r.id; num = r.n; saveId(id);
      key = '';
      poll(g);
    });
  }

  function poll(g) {
    get('/api/poll?id=' + id + '&k=' + encodeURIComponent(key), function (r) {
      if (g !== gen) return;
      if (!r) { status('iBillboard #' + num + ': host unreachable, retrying&hellip;'); setTimeout(function () { if (g === gen) hello(); }, 2000); return; }
      if (r.unknown) { hello(); return; }
      if (r.bye) { if (!hidden()) hello(); return; }
      if (r.k !== key) { key = r.k; show(r.url, g); }
      poll(g);
    });
  }

  function show(url, g) {
    var pre = new Image();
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
    if (hint) hint.style.display = canKeepAwake() && !awake() && !hidden() ? 'block' : 'none';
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

  window.onresize = onResize;
  window.onorientationchange = onResize;
  document.ontouchmove = function (e) { if (e && e.preventDefault) e.preventDefault(); return false; };
  /* iOS doesn't always send click to the document for a tap on a plain page, so also use touchend;
   * both count as a tap that may start playback / wake lock / fullscreen. */
  var lastTap = 0;
  function tap() {
    var now = (new Date()).getTime();
    if (now - lastTap < 500) return;
    lastTap = now;
    statusOn = !statusOn; st.style.display = statusOn ? 'block' : 'none';
    keepAwake();
    goFullscreen();
  }
  document.onclick = tap;
  document.ontouchend = tap;
  hello();
  keepAwake();
})();
