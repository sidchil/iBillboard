#!/usr/bin/env python3
"""iBillboard host.

Serves a tiny web client (works back to Mobile Safari on iOS 3, and Android),
an admin page, calibration, and per-device frames.

    .venv/bin/python host/server.py [--port 8080]

Devices open  http://<host-ip>:8080/        (Add to Home Screen for fullscreen)
You open      http://<host-ip>:8080/admin   (e.g. on the phone taking the photo)
"""
import argparse
import shutil
import tempfile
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
import video  # noqa: E402
import models  # noqa: E402
import mirror  # noqa: E402
from instances import Instance, clean_name, load_zip, slug  # noqa: E402

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "repo")
STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instances")
MAX_BODY = 64 << 20   # largest upload kept in memory (photos, pictures)
MAX_FILE_UPLOAD = (4 << 30) + (64 << 20)  # videos, and instance zips that contain one
LIVE_RE = re.compile(r"^/live/([0-9a-f]{8})/(\d{1,9})/(\d{1,9})\.jpg$")
MEDIA_RE = re.compile(r"^/media/([0-9a-f]{8})/([0-9a-f]{12})(\.mp4|\.m4a|/(\d{1,7})\.jpg)$")
LIB_RE = re.compile(r"^[a-z0-9-]{1,60}$")
POLL_TIMEOUT = 20.0
LIVE_PORT = None   # main port + 1: mirrored frames only, so they never queue behind a long-poll
HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.\-]{1,253}$")
OFFLINE_GRACE = 10.0  # seconds past an expected poll before a silent device counts as offline
ID_RE = re.compile(r"^[0-9a-f]{8}$")
FONTS = {"cormorant-garamond-latin.woff2": "font/woff2", "cormorant-garamond.woff": "font/woff",
         "OFL.txt": "text/plain; charset=utf-8"}
# Admin page: only this host's own script, styles, fonts and images; no framing, no forms elsewhere.
ADMIN_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
             "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def client_version():
    """Changes whenever the device page's files change, so open pages know to reload."""
    return "%x" % int(sum(os.stat(os.path.join(WEB, f)).st_mtime for f in ("client.html", "client.js")))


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
        self.cap = "v"         # "v" plays video inline, "j" gets the JPEG flipbook
        self.model = ""        # hw.machine, reported by the app (e.g. "iPhone4,1")
        self.backlight = False # the app can set the real screen brightness
        self.live_seq = (None, 0)  # (capture, last frame of it sent to this device)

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
        self.tmp_dir = os.path.join(store_dir, "_tmp")
        os.makedirs(self.session_dir, exist_ok=True)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)
        os.makedirs(self.tmp_dir, exist_ok=True)
        self.host_audio = video.HostAudio()
        self.mirror = None         # the running screen capture (mirror.Mirror), at most one
        self.mirror_inst = None    # the instance it shows on
        self.mirror_ver = 0        # bumps on every start, so devices start a fresh stream
        with self.cv:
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
        self._kick(inst)
        self.cv.notify_all()
        if save:
            self._save_session()

    # ---- video (call with self.cv held) ----

    def _media(self, inst_id):
        return os.path.join(self.store, "_media", inst_id)

    def _video_on(self, inst):
        return bool(inst.video_src and inst.video_ready and inst.video_ready == inst.video_want)

    def _kick(self, inst):
        """Make sure the clips for the current layout exist, or are being made."""
        if not inst.video_src or inst.layout is None:
            inst.video_want = None
            if inst.job:
                inst.job.cancel()
                inst.job = None
            return
        flip = {m for m in inst.layout.devices if inst.caps.get(m) == "j"}
        try:
            key = video.render_key(inst.video_src, inst.layout, inst.fit, flip)
        except OSError:
            return
        inst.video_want = key
        if inst.video_ready == key or (inst.job and inst.job.key == key):
            return
        if inst.job:
            inst.job.cancel()
            inst.job = None
        out = os.path.join(self._media(inst.id), "r-" + key)
        meta = video.load_meta(out)
        if meta:
            return self._ready(inst, key, meta)
        inst.video_error = None
        job = video.RenderJob(inst.video_src, inst.video_info, inst.layout, inst.fit, flip, out,
                              lambda j, meta: self._job_done(inst, j, meta))
        job.key = key  # set before the job can finish: _job_done waits for self.cv, which we hold
        inst.job = job

    def _job_done(self, inst, job, meta):
        with self.cv:
            if inst.job is not job:
                return
            inst.job = None
            if meta is None:
                inst.video_error = job.error
            elif self.instances.get(inst.id) is inst and job.key == inst.video_want:
                self._ready(inst, job.key, meta)
            self.cv.notify_all()

    def _ready(self, inst, key, meta):
        inst.video_ready, inst.video_meta = key, meta
        inst.play_start = time.time() + 2.5  # time for every device to load its clip
        inst.play_ver += 1
        media = self._media(inst.id)
        for f in os.listdir(media):
            if f.startswith("r-") and f != "r-" + key:
                shutil.rmtree(os.path.join(media, f), ignore_errors=True)
        self._update_host_audio()
        self.cv.notify_all()

    def _clear_video(self, inst):
        if inst.job:
            inst.job.cancel()
            inst.job = None
        inst.video_src = inst.video_info = inst.video_want = inst.video_ready = inst.video_meta = None
        inst.video_error = None
        shutil.rmtree(self._media(inst.id), ignore_errors=True)
        self._update_host_audio()

    def _update_host_audio(self):
        for inst in self.instances.values():
            if inst.audio_host and self._video_on(inst) and inst.video_meta.get("audio"):
                path = os.path.join(self._media(inst.id), "r-" + inst.video_ready, "audio.m4a")
                return self.host_audio.play(path, inst.play_start, inst.video_meta["dur"])
        self.host_audio.stop()

    def _video_for(self, inst, d):
        m, meta, rk = self._marker(d), inst.video_meta, inst.video_ready
        base = "/media/%s/%s" % (d.id, rk)
        v = {"mp4": base + ".mp4", "dur": meta["dur"], "start": int(inst.play_start * 1000)}
        if os.path.isdir(os.path.join(self._media(inst.id), "r-" + rk, "j%d" % m)):
            v.update(jpg=base + "/", jfps=meta["jfps"], jn=meta["jn"])
        if meta.get("audio"):
            v.update(audio=base + ".m4a", sound=d.id in inst.audio_devs)
        return v

    def _load_video(self, inst):
        """After loading an instance: check its video again and pick up any finished render."""
        if not inst.video_src:
            return
        try:
            inst.video_info = video.probe(inst.video_src)
        except ValueError as e:
            sys.stderr.write("dropping video of %s: %s\n" % (inst.name, e))
            inst.video_src = None
            return
        self._kick(inst)

    def _calibrated(self, inst, d):
        m = inst.members.get(d.id)
        return (inst.layout is not None and m in inst.layout.devices
                and inst.layout.devices[m] == d.geom())

    def frame_key(self, d):
        inst = self.instances[d.inst]
        if inst.mode == "match":
            return "w%s" % inst.id
        if inst.mode == "show" and self._calibrated(inst, d):
            if self.mirror and self.mirror_inst == inst.id:
                return "l%s-%d" % (inst.id, self.mirror_ver)
            if self._video_on(inst):
                return "v%s-%s-%d" % (inst.id, inst.video_ready, inst.play_ver)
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
                _atomic_write(os.path.join(self.session_dir, inst.id + ".zip"), inst.to_zip(embed_video=False))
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
                inst = load_zip(os.path.join(self.session_dir, inst_id + ".zip"), inst_id, self._media(inst_id))
                self.instances[inst_id] = inst
                self._load_video(inst)
            except (OSError, ValueError) as e:
                sys.stderr.write("skipping saved instance %s: %s\n" % (inst_id, e))
        if meta.get("default") in self.instances:
            self.default = meta["default"]
        elif self.instances:
            self.default = next(iter(self.instances))
        if self.instances:
            print("  restored %d instance(s) from the last session" % len(self.instances))

    # ---- device API ----

    def hello(self, dev_id, w, h, dpr, ua, cap="v", model="", backlight=False):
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
            d.cap = "j" if cap == "j" else "v"
            d.model = model if re.match(r"^[A-Za-z]+[0-9]+,[0-9]+$", model or "") else ""
            d.backlight = bool(backlight)
            changed = self._join(d, inst, inst.members.get(d.id))
            m = self._marker(d)
            if inst.caps.get(m) != d.cap:
                inst.caps[m] = d.cap
                self._changed(inst, save=False)
                changed = True
            if changed:
                self._save_session()
            return d, m

    def level(self, d):
        return self.instances[d.inst].levels.get(self._marker(d), 1.0)

    def poll(self, dev_id, key, alive=lambda: True, level=None):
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
                    lv = self.level(d)
                    if k != key or left <= 0 or (level is not None and abs(level - lv) > 0.004):
                        ext = "png" if k[0] in "mw" else "jpg"
                        r = {"k": k, "url": "/frame/%s/%s.%s" % (d.id, k, ext), "n": self._marker(d) + 1, "l": lv,
                             "cv": client_version()}
                        if k.startswith("v"):
                            r["video"] = self._video_for(self.instances[d.inst], d)
                        if k.startswith("l"):
                            r["live"] = "/live/%s/%d/" % (d.id, self.mirror_ver)
                        return r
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
            if k.startswith("l"):  # mirroring: the poster is just black; frames come from /live
                img = np.zeros((max(1, int(d.h)), max(1, int(d.w)), 3), np.uint8)
                return ("image/jpeg", render.encode_jpeg(img))
            if k.startswith("w"):  # brightness matching: plain white
                img = np.full((max(1, int(d.h * d.dpr)), max(1, int(d.w * d.dpr)), 3), 255, np.uint8)
                out = ("image/png", render.encode_png(img))
            elif not k.startswith("m"):  # a still, or a video's first frame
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
            self._clear_video(inst)
            inst.content, inst.content_jpg = img, jpg
            inst.mode = "show"
            self._changed(inst)

    def set(self, inst_id, mode=None, fit=None, test_pattern=False):
        with self.cv:
            inst = self._inst(inst_id)
            if mode in ("markers", "show", "match"):
                inst.mode = mode
            if fit in ("cover", "contain"):
                inst.fit = fit
            if test_pattern:
                self._clear_video(inst)
                inst.content = inst.content_jpg = None
                inst.mode = "show"
            self._changed(inst)

    def set_video(self, inst_id, path):
        """path: an uploaded file, which this takes over (moved, or deleted on failure)."""
        try:
            info = video.probe(path)
            poster = video.first_frame(path, info)
            with self.cv:
                inst = self._inst(inst_id)
                self._clear_video(inst)
                media = self._media(inst.id)
                os.makedirs(media, exist_ok=True)
                src = os.path.join(media, "source." + info["ext"])
                os.replace(path, src)
                inst.video_src, inst.video_info = src, info
                inst.content, inst.content_jpg = poster, render.encode_jpeg(poster, quality=90)
                inst.mode = "show"
                self._changed(inst)
                return {"dur": round(info["dur"], 2), "audio": info["audio"], "calibrated": inst.layout is not None}
        finally:
            if os.path.exists(path):
                os.remove(path)

    def restart_video(self, inst_id):
        with self.cv:
            inst = self._inst(inst_id)
            if self._video_on(inst):
                inst.play_start = time.time() + 1.5
                inst.play_ver += 1
                self._update_host_audio()
                self.cv.notify_all()

    def set_sound(self, inst_id, host, devs):
        with self.cv:
            inst = self._inst(inst_id)
            inst.audio_host = bool(host)
            inst.audio_devs = {x for x in devs if x in inst.members}
            inst.play_ver += 1
            self._update_host_audio()
            self.cv.notify_all()
            self._save_session()

    def media_path(self, dev_id, rk, what):
        """File behind a /media/ URL, or None. what: "mp4", "m4a" or a flipbook frame number."""
        with self.cv:
            d = self.devices.get(dev_id)
            inst = self.instances.get(d.inst) if d else None
            if inst is None or rk != inst.video_ready:
                return None
            base = os.path.join(self._media(inst.id), "r-" + rk)
            if what == "mp4":
                return os.path.join(base, "%d.mp4" % self._marker(d))
            if what == "m4a":
                return os.path.join(base, "audio.m4a")
            return os.path.join(base, "j%d" % self._marker(d), "%d.jpg" % int(what))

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

    def set_level(self, dev_id, v, inst_id=None):
        """Brightness for one device, from its own edge drag or from the admin page."""
        v = round(min(1.0, max(0.05, float(v))), 3)
        with self.cv:
            d = self.devices.get(dev_id)
            inst = self.instances.get(d.inst) if d else None
            if inst is None or (inst_id and inst.id != inst_id):
                raise ValueError("no such device")
            inst.levels[self._marker(d)] = v
            self.cv.notify_all()
            self._save_session()

    def match_by_model(self, inst_id, reset=False):
        """Starting levels from each model's typical maximum brightness (or all back to 100%)."""
        with self.cv:
            inst = self._inst(inst_id)
            known = {}
            for dev_id, m in inst.members.items():
                d = self.devices.get(dev_id)
                nits = models.lookup(d.model)[1] if d else None
                if nits:
                    known[m] = nits
            if reset:
                inst.levels = {}
            elif known:
                target = min(known.values())
                for m, nits in known.items():
                    inst.levels[m] = round(target / float(nits), 3)
            self.cv.notify_all()
            self._save_session()
            return {"matched": len(known) if not reset else 0, "unknown": len(inst.members) - len(known)}

    # ---- screen mirroring ----

    def start_mirror(self, inst_id, source, fps):
        with self.cv:
            inst = self._inst(inst_id)
            if inst.layout is None:
                raise ValueError("calibrate this wall first: mirroring needs to know its shape")
            canvas = inst.layout.canvas
        if not mirror.available():
            raise ValueError("mirroring needs this host to be a Mac")
        self.stop_mirror()
        m = mirror.Mirror(source, canvas, fps)  # builds the helper the first time: can take a minute
        with self.cv:
            self.mirror, self.mirror_inst = m, inst.id
            self.mirror_ver += 1
            if inst.mode == "markers":
                inst.mode = "show"
            self.cv.notify_all()
        return {"size": m.size}

    def stop_mirror(self):
        with self.cv:
            m, self.mirror, self.mirror_inst = self.mirror, None, None
            self.cv.notify_all()
        if m:
            m.stop()

    def live_frame(self, dev_id, ver):
        """The next mirrored frame for one device, as JPEG bytes (waits up to 2 s for a new one)."""
        with self.cv:
            d = self.devices.get(dev_id)
            m = self.mirror
            if d is None or m is None or ver != self.mirror_ver or d.inst != self.mirror_inst:
                return None
            inst = self.instances[d.inst]
            if not self._calibrated(inst, d):
                return None
            mk = self._marker(d)
            after = d.live_seq[1] if d.live_seq[0] is m else 0  # a new capture counts from 0 again
            lay, fit = inst.layout, inst.fit
            scale = 1.0  # point size: a quarter of the data of Retina pixels, so frames keep up over Wi-Fi
        seq, img = m.next(after, 4.0)
        if img is None:  # nothing changed on screen for a while: send the current picture again
            seq, img = m.next(0, 0)
        if img is None:
            return b""
        d.live_seq = (m, seq)
        W, H = max(1, int(d.w * scale)), max(1, int(d.h * scale))
        A = render.world_to_source(lay.canvas, (img.shape[1], img.shape[0]), fit)
        M = (A @ lay.S[mk] @ np.diag([1.0 / scale, 1.0 / scale, 1.0]))[:2]
        out = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
        ok, jpg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 75])
        return jpg.tobytes() if ok else b""

    def forget_all(self, inst_id):
        """Forget every device in an instance; they rejoin with new numbers when they reconnect."""
        with self.cv:
            inst = self._inst(inst_id)
            for dev_id in list(inst.members):
                d = self.devices.pop(dev_id, None)
                if d is not None:
                    d.inst = None
            inst.members.clear()
            inst.audio_devs.clear()
            self._changed(inst)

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
            self._clear_video(inst)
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
        """Write the instance (with its video) to a temp file. Returns (name, path); caller deletes."""
        with self.cv:
            inst = self._inst(inst_id)
            fd, path = tempfile.mkstemp(suffix=".zip", dir=self.tmp_dir)
            with os.fdopen(fd, "wb") as f:
                inst.write_zip(f)
            return slug(inst.name), path

    def open_zip(self, data):
        """Open a saved instance (bytes or a file path) alongside the others; its devices move into it."""
        inst_id = secrets.token_hex(4)
        try:
            inst = load_zip(data, inst_id, self._media(inst_id))
            if inst.video_src:
                inst.video_info = video.probe(inst.video_src)
        except Exception:
            shutil.rmtree(self._media(inst_id), ignore_errors=True)
            raise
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
        name, tmp = self.export(inst_id)
        os.replace(tmp, self._lib_path(name))
        return name

    def open_from_library(self, name):
        return self.open_zip(self._lib_path(name))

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
                        "calibrated": cal, "rms_px": round(inst.layout.rms[m], 2) if cal else None,
                        "plays": inst.caps.get(m), "level": inst.levels.get(m, 1.0),
                        "model": models.lookup(d.model)[0] if d else None,
                        "backlight": bool(d and d.backlight)}

            return {
                "instances": [{"id": i.id, "name": i.name, "default": i.id == self.default,
                               "devices": len(i.members),
                               "online": sum(1 for x in i.members if x in self.devices
                                             and self._online(self.devices[x], now))}
                              for i in self.instances.values()],
                "id": inst.id, "name": inst.name,
                "mode": inst.mode, "fit": inst.fit, "quarter_turns": inst.quarter_turns,
                "content": ("video" if inst.video_src else "test pattern" if inst.content is None
                            else "%dx%d image" % inst.content.shape[1::-1]),
                "has_layout": inst.layout is not None, "has_debug": inst.debug_jpg is not None,
                "video": None if not inst.video_src else {
                    "dur": round(inst.video_info["dur"], 1), "audio": inst.video_info["audio"],
                    "ready": self._video_on(inst), "error": inst.video_error,
                    "progress": round(inst.job.progress, 3) if inst.job else None,
                    "waiting": inst.layout is None},
                "sound": {"host": inst.audio_host, "devices": sorted(inst.audio_devs)},
                "mirror": dict(self.mirror.info(), here=self.mirror_inst == inst.id,
                               elsewhere=None if self.mirror_inst == inst.id
                               else self.instances[self.mirror_inst].name) if self.mirror else None,
                "mirror_ok": mirror.available(),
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
        headers = dict(headers or {})
        self.send_header("Cache-Control", headers.pop("Cache-Control", "max-age=86400" if cache else "no-store, no-cache"))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def static(self, name, ctype, **kw):
        with open(os.path.join(WEB, name), "rb") as f:
            self.send(200, f.read(), ctype, **kw)

    def video(self, name):
        return self.serve_file(os.path.join(WEB, name), "video/mp4")

    def serve_file(self, path, ctype, cache=True):
        """Serve a file from disk, with byte ranges (Safari refuses video without them)."""
        try:
            f = open(path, "rb")
        except OSError:
            return self.send(404, "not found", "text/plain")
        with f:
            n = os.fstat(f.fileno()).st_size
            a, b = 0, n - 1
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
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(b - a + 1))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            f.seek(a)
            left = b - a + 1
            try:
                while left > 0:
                    chunk = f.read(min(left, 1 << 18))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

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

    def live(self, lm):

        jpg = HOST.live_frame(lm.group(1), int(lm.group(2)))
        if jpg is None:
            return self.send(404, "not mirroring", "text/plain")
        if not jpg:  # no picture captured yet
            return self.send(503, "no picture yet", "text/plain")
        # each frame's URL is unique, so the page may keep it for the swap from preload to screen
        return self.send(200, jpg, "image/jpeg", headers={"Cache-Control": "private, max-age=60"})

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
                                  float(q.get("dpr", 1) or 1), self.headers.get("User-Agent", ""), q.get("cap", "v"),
                                  q.get("model", ""), q.get("bl") == "1")
                return self.send(200, {"id": d.id, "n": m + 1, "cv": client_version()})
            if p == "/api/poll":
                lv = q.get("l")
                r = HOST.poll(q.get("id", ""), q.get("k", ""), self.alive,
                              float(lv) if lv and re.match(r"^[0-9.]{1,6}$", lv) else None)
                if r is None:
                    self.close_connection = True
                    return
                if "live" in r:  # frames come from the second port, a separate queue on the device
                    hn = (self.headers.get("Host") or "").rsplit(":", 1)[0] if not (self.headers.get("Host") or "").startswith("[") else ""
                    if LIVE_PORT and HOSTNAME_RE.match(hn):
                        r["live"] = "http://%s:%d%s" % (hn, LIVE_PORT, r["live"])
                return self.send(200, r)
            if p == "/api/time":
                return self.send(200, {"t": int(time.time() * 1000)})
            mm = MEDIA_RE.match(p)
            if mm:
                what = "mp4" if mm.group(3) == ".mp4" else "m4a" if mm.group(3) == ".m4a" else mm.group(4)
                path = HOST.media_path(mm.group(1), mm.group(2), what)
                if path is None:
                    return self.send(404, "not found", "text/plain")
                ctype = {"mp4": "video/mp4", "m4a": "audio/mp4"}.get(what, "image/jpeg")
                return self.serve_file(path, ctype)
            if p == "/api/log":  # a device page's script error, for debugging old devices
                text = re.sub(r"[^\x20-\x7e]", "?", q.get("m", ""))[:240]
                sys.stderr.write("device %s error: %s\n" % (re.sub(r"[^0-9a-f]", "", q.get("id", ""))[:8], text))
                return self.send(200, {"ok": True})
            if p == "/api/level":  # from the device itself (its right-edge drag)
                HOST.set_level(q.get("id", ""), float(q["v"]))
                return self.send(200, {"ok": True})
            if p == "/api/bye":
                HOST.bye(q.get("id", ""))
                return self.send(200, {"ok": True})
            lm = LIVE_RE.match(p)
            if lm:
                return self.live(lm)
            if p == "/api/screens":
                return self.send(200, {"screens": mirror.screens() if mirror.available() else []})
            if p == "/api/state":
                return self.send(200, HOST.state(q.get("inst")))
            if p == "/api/library":
                return self.send(200, HOST.library())
            if p == "/api/instance/download":
                name, path = HOST.export(q.get("inst", ""))
                try:
                    with open(path, "rb") as f:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Disposition", 'attachment; filename="%s.ibb.zip"' % name)
                        self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        shutil.copyfileobj(f, self.wfile, 1 << 20)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True
                finally:
                    os.remove(path)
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
        inst = q.get("inst", "")
        if u.path in ("/api/video", "/api/instance/upload"):
            return self.post_file(u.path, inst, n)
        if n > MAX_BODY:
            self.close_connection = True
            return self.send(413, {"error": "upload too large (max %d MB)" % (MAX_BODY >> 20)})
        body = self.rfile.read(n) if n > 0 else b""
        try:
            if u.path == "/api/photo":
                return self.send(200, HOST.calibrate(inst, decode_image(body)))
            if u.path == "/api/content":
                HOST.set_content(inst, decode_image(body))
                return self.send(200, {"ok": True})
            if u.path == "/api/mirror":
                src = q.get("source", "virtual")
                fps = min(30, max(5, int(q.get("fps", "20") or 20)))
                if src == "stop":
                    HOST.stop_mirror()
                    return self.send(200, {"ok": True})
                if src != "virtual":
                    if not re.match(r"^\d{1,10}$", src):
                        raise ValueError("bad screen")
                    src = int(src)
                return self.send(200, HOST.start_mirror(inst, src, fps))
            if u.path == "/api/video/restart":
                HOST.restart_video(inst)
                return self.send(200, {"ok": True})
            if u.path == "/api/sound":
                devs = [x for x in q.get("devices", "").split(",") if ID_RE.match(x)]
                HOST.set_sound(inst, q.get("host") == "1", devs)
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
            if u.path == "/api/level":
                HOST.set_level(q.get("id", ""), float(q["v"]), inst)
                return self.send(200, {"ok": True})
            if u.path == "/api/match":
                return self.send(200, HOST.match_by_model(inst, q.get("reset") == "1"))
            if u.path == "/api/forget_all":
                HOST.forget_all(inst)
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


    def post_file(self, path, inst, n):
        """Large uploads (videos, instance zips) go to a temp file instead of memory."""
        if n <= 0 or n > MAX_FILE_UPLOAD:
            self.close_connection = True
            return self.send(413, {"error": "upload too large (max %d GB)" % (MAX_FILE_UPLOAD >> 30)})
        fd, tmp = tempfile.mkstemp(dir=HOST.tmp_dir)
        try:
            with os.fdopen(fd, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("upload interrupted")
                    f.write(chunk)
                    left -= len(chunk)
            if path == "/api/video":
                return self.send(200, HOST.set_video(inst, tmp))
            return self.send(200, {"id": HOST.open_zip(tmp)})
        except Exception as e:
            self.send(400, {"error": "%s: %s" % (type(e).__name__, e)})
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class LiveHandler(Handler):
    """The second port: serves mirrored frames and nothing else."""
    def do_GET(self):
        lm = LIVE_RE.match(urlparse(self.path).path)
        if not lm:
            return self.send(403, {"error": "forbidden"})
        try:
            return self.live(lm)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def do_POST(self):
        return self.send(403, {"error": "forbidden"})

    def do_HEAD(self):
        return self.send(403, {"error": "forbidden"})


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
    global LIVE_PORT
    LIVE_PORT = args.port + 1
    live_srv = ThreadingHTTPServer(("0.0.0.0", LIVE_PORT), LiveHandler)
    live_srv.daemon_threads = True
    threading.Thread(target=live_srv.serve_forever, daemon=True).start()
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
        HOST.stop_mirror()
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
