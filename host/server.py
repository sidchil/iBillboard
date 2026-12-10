#!/usr/bin/env python3
"""iBillboard host.

Serves a tiny web client (works back to Mobile Safari on iOS 3, and Android),
an admin page, calibration, and per-device frames.

    .venv/bin/python host/server.py [--port 8080]

Devices open  http://<host-ip>:8080/        (Add to Home Screen for fullscreen)
You open      http://<host-ip>:8080/admin   (e.g. on the phone taking the photo)
"""
import argparse
import io
import json
import os
import re
import secrets
import select
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import calib  # noqa: E402
import render  # noqa: E402
from instances import Instance, clean_name, load_zip, slug  # noqa: E402

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "repo")
STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instances")
MAX_BODY = 64 << 20   # largest upload accepted (photos, pictures, instance zips)
LIB_RE = re.compile(r"^[a-z0-9-]{1,60}$")
POLL_TIMEOUT = 20.0
OFFLINE_GRACE = 10.0  # seconds past an expected poll before a silent device counts as offline
ID_RE = re.compile(r"^[0-9a-f]{8}$")
FONTS = {"cormorant-garamond-latin.woff2": "font/woff2", "cormorant-garamond.woff": "font/woff",
         "OFL.txt": "text/plain; charset=utf-8"}
# Admin page: only this host's own script, styles, fonts and images; no framing, no forms elsewhere.
ADMIN_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
             "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def decode_image(data):
    """Decode JPEG/PNG/HEIC bytes into BGR, honouring EXIF orientation."""
    from PIL import Image, ImageOps
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


class Device:
    def __init__(self, dev_id):
        self.id = dev_id
        self.inst = None       # id of the instance this device belongs to
        self.w = self.h = 0
        self.dpr = 1.0
        self.ua = ""
        self.last_seen = 0.0
        self.polling = 0       # long-polls currently open
        self.gone = False      # said goodbye, or its connection dropped

    def geom(self):
        return (self.w, self.h, self.dpr)


class Host:
    """All instances and devices. Every method takes self.cv; callers never hold it."""

    def __init__(self, store_dir):
        self.cv = threading.Condition()
        self.devices = {}          # id -> Device
        self.instances = {}        # id -> Instance, in creation order
        self.default = None        # instance new devices join
        self.store = store_dir     # saved instances (library) and the autosaved session
        self.session_dir = os.path.join(store_dir, "_session")
        os.makedirs(self.session_dir, exist_ok=True)
        self._load_session()
        if not self.instances:
            self._new("Instance 1")

    # ---- helpers (call with self.cv held) ----

    def _new(self, name):
        inst = Instance(secrets.token_hex(4), name)
        self.instances[inst.id] = inst
        if self.default is None:
            self.default = inst.id
        return inst

    def _inst(self, inst_id):
        inst = self.instances.get(inst_id)
        if inst is None:
            raise ValueError("no such instance")
        return inst

    def _marker(self, d):
        return self.instances[d.inst].members[d.id]

    def _changed(self, inst, save=True):
        inst.show_ver += 1
        inst.frames.clear()
        inst.prepared = None
        self.cv.notify_all()
        if save:
            self._save_session()

    def _calibrated(self, inst, d):
        m = inst.members.get(d.id)
        return (inst.layout is not None and m in inst.layout.devices
                and inst.layout.devices[m] == d.geom())

    def frame_key(self, d):
        inst = self.instances[d.inst]
        if inst.mode == "show" and self._calibrated(inst, d):
            return "s%s-%d" % (inst.id, inst.show_ver)
        return "m%s-%d-%dx%d@%g" % (inst.id, self._marker(d), d.w, d.h, d.dpr)

    def _join(self, d, inst, marker=None):
        """Move device d into inst (leaving any other instance)."""
        for other in self.instances.values():
            if other is not inst and d.id in other.members:
                del other.members[d.id]
                self._changed(other, save=False)
        changed = d.inst != inst.id
        if d.id not in inst.members:
            inst.members[d.id] = inst.free_marker() if marker is None else marker
            changed = True
        d.inst = inst.id
        m = inst.members[d.id]
        if d.w and inst.geoms.get(m) != d.geom():
            inst.geoms[m] = d.geom()
            changed = True
        if changed:
            self._changed(inst, save=False)
        return changed

    # ---- persistence ----

    def _save_session(self):
        try:
            for inst in self.instances.values():
                _atomic_write(os.path.join(self.session_dir, inst.id + ".zip"), inst.to_zip())
            for f in os.listdir(self.session_dir):
                if f.endswith(".zip") and f[:-4] not in self.instances:
                    os.remove(os.path.join(self.session_dir, f))
            _atomic_write(os.path.join(self.session_dir, "session.json"),
                          json.dumps({"default": self.default, "order": list(self.instances)}).encode())
        except OSError as e:
            sys.stderr.write("could not autosave session: %s\n" % e)

    def _load_session(self):
        try:
            meta = json.load(open(os.path.join(self.session_dir, "session.json")))
        except (OSError, ValueError):
            return
        for inst_id in meta.get("order", []):
            if not ID_RE.match(str(inst_id)):
                continue
            try:
                with open(os.path.join(self.session_dir, inst_id + ".zip"), "rb") as f:
                    self.instances[inst_id] = load_zip(f.read(), inst_id)
            except (OSError, ValueError) as e:
                sys.stderr.write("skipping saved instance %s: %s\n" % (inst_id, e))
        if meta.get("default") in self.instances:
            self.default = meta["default"]
        elif self.instances:
            self.default = next(iter(self.instances))
        if self.instances:
            print("  restored %d instance(s) from the last session" % len(self.instances))

    # ---- device API ----

    def hello(self, dev_id, w, h, dpr, ua):
        with self.cv:
            d = self.devices.get(dev_id) if dev_id else None
            if d is None:
                if not (dev_id and ID_RE.match(dev_id)):
                    dev_id = secrets.token_hex(4)
                d = self.devices[dev_id] = Device(dev_id)
            d.w, d.h, d.dpr, d.ua = w, h, dpr, ua[:200]
            d.last_seen = time.time()
            d.gone = False
            inst = self.instances.get(d.inst)
            if inst is None or d.id not in inst.members:
                # a restored instance may already know this device; otherwise use the default
                inst = next((i for i in self.instances.values() if d.id in i.members), None) \
                    or self.instances[self.default]
            if self._join(d, inst, inst.members.get(d.id)):
                self._save_session()
            return d, self._marker(d)

    def poll(self, dev_id, key, alive=lambda: True):
        """Long-poll for a new frame. Returns None if the client hung up while waiting."""
        deadline = time.time() + POLL_TIMEOUT
        with self.cv:
            d = self.devices.get(dev_id)
            if d is None or d.inst not in self.instances:
                return {"unknown": True}
            d.gone = False
            d.polling += 1
            try:
                while True:
                    if self.devices.get(dev_id) is not d or d.inst not in self.instances \
                            or d.id not in self.instances[d.inst].members:
                        return {"unknown": True}
                    d.last_seen = time.time()
                    if d.gone:
                        return {"bye": True}
                    k = self.frame_key(d)
                    left = deadline - time.time()
                    if k != key or left <= 0:
                        ext = "jpg" if k.startswith("s") else "png"
                        return {"k": k, "url": "/frame/%s/%s.%s" % (d.id, k, ext), "n": self._marker(d) + 1}
                    self.cv.wait(min(left, 1.0))
                    if not alive():
                        d.gone, d.last_seen = True, 0.0
                        return None
            finally:
                d.polling -= 1
                self.cv.notify_all()

    def bye(self, dev_id):
        with self.cv:
            d = self.devices.get(dev_id)
            if d is not None:
                d.gone, d.last_seen = True, 0.0
                self.cv.notify_all()

    def frame(self, dev_id):
        with self.cv:
            d = self.devices.get(dev_id)
            if d is None or d.inst not in self.instances:
                return None
            inst = self.instances[d.inst]
            m = self._marker(d)
            k = self.frame_key(d)
            hit = inst.frames.get((dev_id, k))
            if hit:
                return hit
            if k.startswith("s"):
                if not inst.prepared or inst.prepared[0] != inst.show_ver:
                    src = inst.content if inst.content is not None else render.test_pattern(inst.layout.canvas)
                    s, A = render.prepare_source(src, inst.layout, inst.fit)
                    inst.prepared = (inst.show_ver, s, A)
                _, s, A = inst.prepared
                out = ("image/jpeg", render.encode_jpeg(render.device_frame(s, A, inst.layout, m)))
            else:
                img = calib.render_marker(m, d.w, d.h, d.dpr, "iBillboard #%d" % (m + 1))
                out = ("image/png", render.encode_png(img))
            inst.frames[(dev_id, k)] = out
            return out

    # ---- admin: one instance ----

    def calibrate(self, inst_id, photo):
        det = calib.detect(photo)
        with self.cv:
            inst = self._inst(inst_id)
            inst.photo, inst.detections = photo, det
            return self._solve(inst)

    def _solve(self, inst):
        result = inst.resolve()
        if inst.layout is not None:
            inst.mode = "show"
        inst.debug_jpg = (render.encode_jpeg(calib.debug_image(inst.photo, inst.detections, inst.layout))
                          if inst.photo is not None else None)
        self._changed(inst)
        return result

    def rotate(self, inst_id):
        with self.cv:
            inst = self._inst(inst_id)
            inst.quarter_turns = (inst.quarter_turns + 1) % 4
            if inst.detections:
                self._solve(inst)
            else:
                self._changed(inst)

    def set_content(self, inst_id, img):
        jpg = render.encode_jpeg(img, quality=92)
        with self.cv:
            inst = self._inst(inst_id)
            inst.content, inst.content_jpg = img, jpg
            inst.mode = "show"
            self._changed(inst)

    def set(self, inst_id, mode=None, fit=None, test_pattern=False):
        with self.cv:
            inst = self._inst(inst_id)
            if mode in ("markers", "show"):
                inst.mode = mode
            if fit in ("cover", "contain"):
                inst.fit = fit
            if test_pattern:
                inst.content = inst.content_jpg = None
                inst.mode = "show"
            self._changed(inst)

    def preview(self, inst_id):
        with self.cv:
            inst = self._inst(inst_id)
            if inst.layout is None:
                return None
            if inst.preview_png is None:
                inst.preview_png = render.encode_png(calib.preview_image(inst.layout))
            return inst.preview_png

    def debug(self, inst_id):
        with self.cv:
            return self._inst(inst_id).debug_jpg

    # ---- admin: devices ----

    def forget(self, dev_id):
        with self.cv:
            d = self.devices.pop(dev_id, None)
            for inst in self.instances.values():
                if dev_id in inst.members:
                    del inst.members[dev_id]
                    self._changed(inst, save=False)
            if d is not None:
                d.inst = None
            self._save_session()

    def move(self, dev_id, inst_id):
        with self.cv:
            d = self.devices.get(dev_id)
            if d is None:
                raise ValueError("no such device")
            self._join(d, self._inst(inst_id))
            self._save_session()

    # ---- admin: instances ----

    def new_instance(self, name, take_from=None):
        with self.cv:
            inst = self._new(name or "Instance %d" % (len(self.instances) + 1))
            self.default = inst.id
            if take_from in self.instances:
                for dev_id in list(self.instances[take_from].members):
                    if dev_id in self.devices:
                        self._join(self.devices[dev_id], inst)
            self._save_session()
            return inst.id

    def rename(self, inst_id, name):
        with self.cv:
            self._inst(inst_id).name = clean_name(name)
            self._save_session()

    def make_default(self, inst_id):
        with self.cv:
            self.default = self._inst(inst_id).id
            self._save_session()

    def close(self, inst_id):
        """Close an instance; its devices move to the default (or the first other) instance."""
        with self.cv:
            inst = self._inst(inst_id)
            if len(self.instances) == 1:
                raise ValueError("can't close the only instance; make a new one first")
            del self.instances[inst_id]
            if self.default == inst_id:
                self.default = next(iter(self.instances))
            target = self.instances[self.default]
            for dev_id in list(inst.members):
                if dev_id in self.devices:
                    self._join(self.devices[dev_id], target)
            self._save_session()
            return self.default

    def export(self, inst_id):
        with self.cv:
            inst = self._inst(inst_id)
            return slug(inst.name), inst.to_zip()

    def open_zip(self, data):
        """Open a saved instance alongside the others; its known devices move into it."""
        inst = load_zip(data, secrets.token_hex(4))
        with self.cv:
            self.instances[inst.id] = inst
            for dev_id in list(inst.members):
                d = self.devices.get(dev_id)
                if d is not None:
                    self._join(d, inst, inst.members[dev_id])
            self.default = inst.id
            self._changed(inst)
            return inst.id

    # library: saved instances kept on this host
    def _lib_path(self, name):
        if not LIB_RE.match(name or ""):
            raise ValueError("bad saved instance name")
        return os.path.join(self.store, name + ".ibb.zip")

    def library(self):
        out = []
        for f in sorted(os.listdir(self.store)):
            if f.endswith(".ibb.zip") and LIB_RE.match(f[:-8]):
                st = os.stat(os.path.join(self.store, f))
                out.append({"name": f[:-8], "size": st.st_size, "saved": int(st.st_mtime)})
        return out

    def save_to_library(self, inst_id):
        name, data = self.export(inst_id)
        _atomic_write(self._lib_path(name), data)
        return name

    def open_from_library(self, name):
        with open(self._lib_path(name), "rb") as f:
            return self.open_zip(f.read())

    def delete_from_library(self, name):
        os.remove(self._lib_path(name))

    # ---- admin: state ----

    def _online(self, d, now):
        if d.gone:
            return False
        return d.polling > 0 or now - d.last_seen < POLL_TIMEOUT + OFFLINE_GRACE

    def state(self, inst_id=None):
        now = time.time()
        with self.cv:
            inst = self.instances.get(inst_id) or self.instances[self.default]

            def dev(dev_id, m):
                d = self.devices.get(dev_id)
                cal = d is not None and self._calibrated(inst, d)
                g = d.geom() if d is not None and d.w else inst.geoms.get(m, (0, 0, 1))
                return {"id": dev_id, "n": m + 1, "w": g[0], "h": g[1], "dpr": g[2],
                        "ua": d.ua if d else "", "online": d is not None and self._online(d, now),
                        "calibrated": cal, "rms_px": round(inst.layout.rms[m], 2) if cal else None}

            return {
                "instances": [{"id": i.id, "name": i.name, "default": i.id == self.default,
                               "devices": len(i.members),
                               "online": sum(1 for x in i.members if x in self.devices
                                             and self._online(self.devices[x], now))}
                              for i in self.instances.values()],
                "id": inst.id, "name": inst.name,
                "mode": inst.mode, "fit": inst.fit, "quarter_turns": inst.quarter_turns,
                "content": "test pattern" if inst.content is None else "%dx%d image" % inst.content.shape[1::-1],
                "has_layout": inst.layout is not None, "has_debug": inst.debug_jpg is not None,
                "show_ver": inst.show_ver,
                "devices": [dev(x, m) for x, m in sorted(inst.members.items(), key=lambda kv: kv[1])],
            }


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


HOST = None


class Handler(BaseHTTPRequestHandler):
    server_version = "iBillboard/0.1"

    def log_message(self, fmt, *args):
        if "/api/poll" not in self.path and "/api/state" not in self.path:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def alive(self):
        """False once the client has closed the connection (app killed, page closed)."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            if not readable:
                return True
            return self.connection.recv(1, socket.MSG_PEEK) != b""
        except OSError:
            return False

    def send(self, code, body, ctype="application/json", cache=False, headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store, no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def static(self, name, ctype, **kw):
        with open(os.path.join(WEB, name), "rb") as f:
            self.send(200, f.read(), ctype, **kw)

    def video(self, name):
        """Serve a small video with byte-range support; Safari refuses video without it."""
        with open(os.path.join(WEB, name), "rb") as f:
            data = f.read()
        n = len(data)
        m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                a = int(m.group(1))
                b = min(int(m.group(2)), n - 1) if m.group(2) else n - 1
            else:  # suffix range: last N bytes
                a, b = max(0, n - int(m.group(2))), n - 1
            if a > b or a >= n:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % n)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, n))
            data = data[a:b + 1]
        else:
            self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def repo(self, rel):
        """Cydia/APT repo built by tools/make_repo.py (add http://<host>:8080/repo/ in Cydia)."""
        base = os.path.realpath(REPO)
        path = os.path.realpath(os.path.join(base, rel))
        if path != base and not path.startswith(base + os.sep):
            return self.send(404, "not found", "text/plain")
        if os.path.isdir(path):
            return self.send(200, "iBillboard Cydia repo. Add this URL as a source in Cydia.\n", "text/plain")
        if not os.path.isfile(path):
            return self.send(404, "not found", "text/plain")
        ctype = {".deb": "application/vnd.debian.binary-package", ".gz": "application/gzip",
                 ".bz2": "application/x-bzip2"}.get(os.path.splitext(path)[1], "text/plain")
        with open(path, "rb") as f:
            self.send(200, f.read(), ctype)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        try:
            if p in ("/", "/index.html"):
                return self.static("client.html", "text/html; charset=utf-8")
            if p == "/wake.mp4":
                return self.video("wake.mp4")
            if p == "/repo" or p.startswith("/repo/"):
                return self.repo(p[len("/repo"):].lstrip("/"))
            if p == "/client.js":
                return self.static("client.js", "application/javascript")
            if p == "/admin":
                return self.static("admin.html", "text/html; charset=utf-8", headers={
                    "Content-Security-Policy": ADMIN_CSP, "X-Frame-Options": "DENY",
                    "Referrer-Policy": "no-referrer"})
            if p == "/admin.css":
                return self.static("admin.css", "text/css; charset=utf-8")
            if p == "/admin.js":
                return self.static("admin.js", "application/javascript; charset=utf-8")
            if p.startswith("/fonts/") and p[7:] in FONTS:
                return self.static("fonts/" + p[7:], FONTS[p[7:]], cache=True)
            if p == "/api/hello":
                d, m = HOST.hello(q.get("id", ""), int(float(q["w"])), int(float(q["h"])),
                                  float(q.get("dpr", 1) or 1), self.headers.get("User-Agent", ""))
                return self.send(200, {"id": d.id, "n": m + 1})
            if p == "/api/poll":
                r = HOST.poll(q.get("id", ""), q.get("k", ""), self.alive)
                if r is None:
                    self.close_connection = True
                    return
                return self.send(200, r)
            if p == "/api/bye":
                HOST.bye(q.get("id", ""))
                return self.send(200, {"ok": True})
            if p == "/api/state":
                return self.send(200, HOST.state(q.get("inst")))
            if p == "/api/library":
                return self.send(200, HOST.library())
            if p == "/api/instance/download":
                name, data = HOST.export(q.get("inst", ""))
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="%s.ibb.zip"' % name)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            m = re.match(r"^/frame/([0-9a-f]{8})/", p)
            if m:
                f = HOST.frame(m.group(1))
                return self.send(200, f[1], f[0], cache=True) if f else self.send(404, "no device", "text/plain")
            if p == "/debug.jpg":
                img = HOST.debug(q.get("inst", ""))
                return self.send(200, img, "image/jpeg") if img else self.send(404, "none", "text/plain")
            if p == "/preview.png":
                img = HOST.preview(q.get("inst", ""))
                return self.send(200, img, "image/png") if img else self.send(404, "none", "text/plain")
            self.send(404, "not found", "text/plain")
        except (KeyError, ValueError) as e:
            self.send(400, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        # Only the admin page sends this header. A page on another site can't add it
        # without a CORS preflight, which this server never approves, so other sites
        # open in the same browser can't drive the host.
        if self.headers.get("X-IBB") != "1":
            return self.send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send(400, {"error": "bad Content-Length"})
        if n > MAX_BODY:
            self.close_connection = True
            return self.send(413, {"error": "upload too large (max %d MB)" % (MAX_BODY >> 20)})
        body = self.rfile.read(n) if n > 0 else b""
        inst = q.get("inst", "")
        try:
            if u.path == "/api/photo":
                return self.send(200, HOST.calibrate(inst, decode_image(body)))
            if u.path == "/api/content":
                HOST.set_content(inst, decode_image(body))
                return self.send(200, {"ok": True})
            if u.path == "/api/set":
                HOST.set(inst, q.get("mode"), q.get("fit"), q.get("test") == "1")
                return self.send(200, {"ok": True})
            if u.path == "/api/rotate":
                HOST.rotate(inst)
                return self.send(200, {"ok": True})
            if u.path == "/api/forget":
                HOST.forget(q.get("id", ""))
                return self.send(200, {"ok": True})
            if u.path == "/api/move":
                HOST.move(q.get("id", ""), inst)
                return self.send(200, {"ok": True})
            if u.path == "/api/instance/new":
                return self.send(200, {"id": HOST.new_instance(clean_name(q.get("name"), ""), q.get("take"))})
            if u.path == "/api/instance/rename":
                HOST.rename(inst, q.get("name", ""))
                return self.send(200, {"ok": True})
            if u.path == "/api/instance/default":
                HOST.make_default(inst)
                return self.send(200, {"ok": True})
            if u.path == "/api/instance/close":
                return self.send(200, {"id": HOST.close(inst)})
            if u.path == "/api/instance/upload":
                return self.send(200, {"id": HOST.open_zip(body)})
            if u.path == "/api/library/save":
                return self.send(200, {"name": HOST.save_to_library(inst)})
            if u.path == "/api/library/open":
                return self.send(200, {"id": HOST.open_from_library(q.get("name", ""))})
            if u.path == "/api/library/delete":
                HOST.delete_from_library(q.get("name", ""))
                return self.send(200, {"ok": True})
            self.send(404, "not found", "text/plain")
        except Exception as e:  # report decode/solve failures to the admin page
            self.send(400, {"error": "%s: %s" % (type(e).__name__, e)})


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--store", default=STORE, help="folder for saved instances and the autosaved session")
    args = ap.parse_args()
    global HOST
    os.makedirs(args.store, exist_ok=True)
    HOST = Host(args.store)
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    srv.daemon_threads = True
    ip = lan_ip()
    print("iBillboard host running")
    print("  devices: http://%s:%d/" % (ip, args.port))
    print("  admin:   http://%s:%d/admin" % (ip, args.port))
    zc = advertise(ip, args.port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if zc:
            zc.unregister_all_services()
            zc.close()


def advertise(ip, port):
    """Announce the host over Bonjour (_ibillboard._tcp) so native clients find it."""
    try:
        from zeroconf import ServiceInfo, Zeroconf
    except ImportError:
        print("  (bonjour off: pip install zeroconf to let native clients find this host)")
        return None
    name = socket.gethostname().split(".")[0] or "host"
    info = ServiceInfo("_ibillboard._tcp.local.", "iBillboard on %s._ibillboard._tcp.local." % name,
                       addresses=[socket.inet_aton(ip)], port=port,
                       server="ibillboard-%s.local." % name.lower())
    try:
        zc = Zeroconf()
        zc.register_service(info, allow_name_change=True)
    except Exception as e:  # never let discovery stop the server
        print("  (bonjour failed: %s)" % e)
        return None
    print("  bonjour: advertising _ibillboard._tcp")
    return zc


if __name__ == "__main__":
    main()
