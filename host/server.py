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

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "repo")
POLL_TIMEOUT = 20.0
OFFLINE_GRACE = 10.0  # seconds past an expected poll before a silent device counts as offline
ID_RE = re.compile(r"^[0-9a-f]{8}$")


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
    def __init__(self, dev_id, marker):
        self.id, self.marker = dev_id, marker
        self.w = self.h = 0
        self.dpr = 1.0
        self.ua = ""
        self.last_seen = 0.0
        self.polling = 0       # long-polls currently open
        self.gone = False      # said goodbye, or its connection dropped

    def geom(self):
        return (self.w, self.h, self.dpr)


class Host:
    def __init__(self):
        self.cv = threading.Condition()
        self.devices = {}          # id -> Device
        self.mode = "markers"      # markers | show
        self.content = None        # BGR image, or None for the test pattern
        self.fit = "cover"
        self.quarter_turns = 0
        self.layout = None
        self.detections = None
        self.photo = None
        self.show_ver = 0          # bumps whenever what "show" renders changes
        self.prepared = None       # (show_ver, src, A)
        self.frames = {}           # (id, key) -> (mime, bytes)
        self.debug_jpg = None
        self.preview_png = None

    # -- helpers (call with self.cv held) --

    def _changed(self):
        self.show_ver += 1
        self.frames.clear()
        self.cv.notify_all()

    def _calibrated(self, d):
        return (self.layout is not None and d.marker in self.layout.devices
                and self.layout.devices[d.marker] == d.geom())

    def frame_key(self, d):
        if self.mode == "show" and self._calibrated(d):
            return "s%d" % self.show_ver
        return "m%d-%dx%d@%g" % (d.marker, d.w, d.h, d.dpr)

    # -- device API --

    def hello(self, dev_id, w, h, dpr, ua):
        with self.cv:
            d = self.devices.get(dev_id) if dev_id else None
            if d is None:
                used = {x.marker for x in self.devices.values()}
                free = [m for m in range(calib.MAX_MARKERS) if m not in used]
                if not free:
                    raise ValueError("too many devices")
                if not (dev_id and ID_RE.match(dev_id)):
                    dev_id = secrets.token_hex(4)
                d = self.devices[dev_id] = Device(dev_id, free[0])
            d.w, d.h, d.dpr, d.ua = w, h, dpr, ua[:200]
            d.last_seen = time.time()
            d.gone = False
            self.cv.notify_all()
            return d

    def poll(self, dev_id, key, alive=lambda: True):
        """Long-poll for a new frame. Returns None if the client hung up while waiting."""
        deadline = time.time() + POLL_TIMEOUT
        with self.cv:
            d = self.devices.get(dev_id)
            if d is None:
                return {"unknown": True}
            d.gone = False
            d.polling += 1
            try:
                while True:
                    if self.devices.get(dev_id) is not d:
                        return {"unknown": True}
                    d.last_seen = time.time()
                    if d.gone:
                        return {"bye": True}
                    k = self.frame_key(d)
                    left = deadline - time.time()
                    if k != key or left <= 0:
                        ext = "jpg" if k.startswith("s") else "png"
                        return {"k": k, "url": "/frame/%s/%s.%s" % (d.id, k, ext), "n": d.marker + 1}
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
            if d is None:
                return None
            k = self.frame_key(d)
            hit = self.frames.get((dev_id, k))
            if hit:
                return hit
            if k.startswith("s"):
                if not self.prepared or self.prepared[0] != self.show_ver:
                    src = self.content if self.content is not None else render.test_pattern(self.layout.canvas)
                    s, A = render.prepare_source(src, self.layout, self.fit)
                    self.prepared = (self.show_ver, s, A)
                _, s, A = self.prepared
                out = ("image/jpeg", render.encode_jpeg(render.device_frame(s, A, self.layout, d.marker)))
            else:
                img = calib.render_marker(d.marker, d.w, d.h, d.dpr, "iBillboard #%d" % (d.marker + 1))
                out = ("image/png", render.encode_png(img))
            self.frames[(dev_id, k)] = out
            return out

    # -- admin API --

    def calibrate(self, photo):
        det = calib.detect(photo)
        with self.cv:
            self.photo, self.detections = photo, det
            return self._solve()

    def _solve(self):
        geoms = {d.marker: d.geom() for d in self.devices.values() if d.w}
        found = sorted(m for m in geoms if m in self.detections)
        result = {
            "found": [m + 1 for m in found],
            "missing": sorted(m + 1 for m in geoms if m not in self.detections),
            "unregistered": sorted(m + 1 for m in self.detections if m not in geoms),
        }
        if found:
            self.layout = calib.solve_layout(self.detections, geoms, self.quarter_turns)
            self.mode = "show"
            result["layout"] = self.layout.to_json()
        self.debug_jpg = render.encode_jpeg(calib.debug_image(self.photo, self.detections, self.layout))
        self.preview_png = render.encode_png(calib.preview_image(self.layout)) if self.layout else None
        self._changed()
        return result

    def rotate(self):
        with self.cv:
            self.quarter_turns = (self.quarter_turns + 1) % 4
            if self.detections is not None:
                self._solve()

    def set_content(self, img):
        with self.cv:
            self.content = img
            self.mode = "show"
            self._changed()

    def set(self, mode=None, fit=None, test_pattern=False):
        with self.cv:
            if mode in ("markers", "show"):
                self.mode = mode
            if fit in ("cover", "contain"):
                self.fit = fit
            if test_pattern:
                self.content = None
                self.mode = "show"
            self._changed()

    def forget(self, dev_id):
        with self.cv:
            self.devices.pop(dev_id, None)
            self._changed()

    def _online(self, d, now):
        if d.gone:
            return False
        return d.polling > 0 or now - d.last_seen < POLL_TIMEOUT + OFFLINE_GRACE

    def state(self):
        now = time.time()
        with self.cv:
            return {
                "mode": self.mode, "fit": self.fit, "quarter_turns": self.quarter_turns,
                "content": "test pattern" if self.content is None else "%dx%d image" % self.content.shape[1::-1],
                "has_debug": self.debug_jpg is not None, "show_ver": self.show_ver,
                "devices": [{
                    "id": d.id, "n": d.marker + 1, "w": d.w, "h": d.h, "dpr": d.dpr, "ua": d.ua,
                    "online": self._online(d, now),
                    "calibrated": self._calibrated(d),
                    "rms_px": round(self.layout.rms[d.marker], 2) if self._calibrated(d) else None,
                } for d in sorted(self.devices.values(), key=lambda x: x.marker)],
            }


HOST = Host()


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

    def send(self, code, body, ctype="application/json", cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store, no-cache")
        self.end_headers()
        self.wfile.write(body)

    def static(self, name, ctype):
        with open(os.path.join(WEB, name), "rb") as f:
            self.send(200, f.read(), ctype)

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
                return self.static("admin.html", "text/html; charset=utf-8")
            if p == "/api/hello":
                d = HOST.hello(q.get("id", ""), int(float(q["w"])), int(float(q["h"])),
                               float(q.get("dpr", 1) or 1), self.headers.get("User-Agent", ""))
                return self.send(200, {"id": d.id, "n": d.marker + 1})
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
                return self.send(200, HOST.state())
            m = re.match(r"^/frame/([0-9a-f]{8})/", p)
            if m:
                f = HOST.frame(m.group(1))
                return self.send(200, f[1], f[0], cache=True) if f else self.send(404, "no device", "text/plain")
            if p == "/debug.jpg" and HOST.debug_jpg:
                return self.send(200, HOST.debug_jpg, "image/jpeg")
            if p == "/preview.png" and HOST.preview_png:
                return self.send(200, HOST.preview_png, "image/png")
            self.send(404, "not found", "text/plain")
        except (KeyError, ValueError) as e:
            self.send(400, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n) if n else b""
        try:
            if u.path == "/api/photo":
                return self.send(200, HOST.calibrate(decode_image(body)))
            if u.path == "/api/content":
                HOST.set_content(decode_image(body))
                return self.send(200, {"ok": True})
            if u.path == "/api/set":
                HOST.set(q.get("mode"), q.get("fit"), q.get("test") == "1")
                return self.send(200, {"ok": True})
            if u.path == "/api/rotate":
                HOST.rotate()
                return self.send(200, {"ok": True})
            if u.path == "/api/forget":
                HOST.forget(q.get("id", ""))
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
    args = ap.parse_args()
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
