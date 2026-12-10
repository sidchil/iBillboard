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

  function measure() {
    W = window.innerWidth; H = window.innerHeight; DPR = window.devicePixelRatio || 1;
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

  window.onresize = onResize;
  window.onorientationchange = onResize;
  document.ontouchmove = function (e) { if (e && e.preventDefault) e.preventDefault(); return false; };
  document.onclick = function () { statusOn = !statusOn; st.style.display = statusOn ? 'block' : 'none'; };
  hello();
})();
