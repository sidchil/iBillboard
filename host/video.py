"""Video for the wall: check an uploaded video, then cut it into one clip per device.

Every device gets its own H.264 Baseline clip, warped exactly like a still picture would
be (Baseline decodes in hardware on every iPhone back to the 3GS). Devices that can't play
video inline (Safari on iPhones before iOS 10) get a low-frame-rate JPEG flipbook instead.
The audio, if any, goes to a separate AAC file so any device, or the host, can play it.

ffmpeg/ffprobe only ever read local files here (-protocol_whitelist file), and only from
a short list of container formats, so a crafted upload can't make them fetch URLs or
follow playlists.
"""
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time

import cv2
import numpy as np

import render
from calib import sim_scale

# ffprobe format_name -> (demuxer to force, file extension to store under)
FORMATS = {
    "mov,mp4,m4a,3gp,3g2,mj2": ("mov", "mp4"),
    "matroska,webm": ("matroska", "mkv"),
    "avi": ("avi", "avi"),
    "mpegts": ("mpegts", "ts"),
}
EXTS = {ext for _, ext in FORMATS.values()}
MAX_PIXELS = 1920 * 1088   # per device clip; bigger screens get a scaled clip
MAX_FPS = 30
JPEG_FPS = 8
JPEG_QUALITY = 72
MAX_DURATION = 3 * 3600


def _ff(args):
    return ["-hide_banner", "-v", "error", "-protocol_whitelist", "file"] + args


def probe(path):
    """Return info about a video file, or raise ValueError if it isn't one we accept."""
    try:
        out = subprocess.run(["ffprobe"] + _ff(["-show_format", "-show_streams", "-of", "json", path]),
                             capture_output=True, timeout=60).stdout
        j = json.loads(out or b"{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise ValueError("could not read the video")
    fmt = (j.get("format") or {}).get("format_name", "")
    if fmt not in FORMATS:
        raise ValueError("unsupported video format (%s); use MP4, MOV, MKV/WebM, AVI or TS" % (fmt or "unknown"))
    streams = j.get("streams") or []
    vs = next((s for s in streams if s.get("codec_type") == "video"
               and not (s.get("disposition") or {}).get("attached_pic")), None)
    if vs is None:
        raise ValueError("no video track found")
    w, h = int(vs.get("width") or 0), int(vs.get("height") or 0)
    if not (0 < w <= 8192 and 0 < h <= 8192):
        raise ValueError("bad video size")
    rot = 0
    for sd in vs.get("side_data_list") or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    rot = int(float((vs.get("tags") or {}).get("rotate", rot)))
    if abs(rot) % 180 == 90:  # phone videos: ffmpeg rotates them upright while decoding
        w, h = h, w
    fps = 30.0
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            a, b = (vs.get(key) or "0/0").split("/")
            if float(b) > 0 and 1 <= float(a) / float(b) <= 240:
                fps = float(a) / float(b)
                break
        except ValueError:
            pass
    try:
        dur = float((j.get("format") or {}).get("duration") or vs.get("duration") or 0)
    except ValueError:
        dur = 0
    if not 0.1 <= dur <= MAX_DURATION:
        raise ValueError("video must be between 0.1 s and %d h long" % (MAX_DURATION // 3600))
    demux, ext = FORMATS[fmt]
    return {"demux": demux, "ext": ext, "w": w, "h": h, "fps": fps, "dur": dur,
            "audio": any(s.get("codec_type") == "audio" for s in streams)}


def first_frame(path, info):
    """The first frame as a BGR image (shown while the clips are prepared, and as the poster)."""
    out = subprocess.run(["ffmpeg", "-nostdin"] + _ff(["-f", info["demux"], "-i", path, "-frames:v", "1",
                                           "-f", "image2pipe", "-c:v", "png", "pipe:1"]),
                         capture_output=True, timeout=120).stdout
    img = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR) if out else None
    if img is None:
        raise ValueError("could not decode the video")
    return img


def clip_size(w, h, dpr):
    """Pixel size of a device's clip: its screen, capped at MAX_PIXELS, even numbers for H.264."""
    W, H = w * dpr, h * dpr
    f = min(1.0, (MAX_PIXELS / float(W * H)) ** 0.5)
    return max(16, int(W * f) // 2 * 2), max(16, int(H * f) // 2 * 2)


def render_key(src_path, layout, fit, flipbook):
    """Identifies one rendering, so finished renders are reused (also across restarts)."""
    st = os.stat(src_path)
    doc = {"v": 2, "src": [st.st_size, int(st.st_mtime)], "fit": fit,
           "canvas": [round(c, 2) for c in layout.canvas], "jpeg": sorted(flipbook),
           "dev": {str(m): [list(layout.devices[m]), np.round(layout.S[m], 5).tolist()]
                   for m in sorted(layout.devices)}}
    return hashlib.sha1(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:12]


class RenderJob:
    """Renders all clips for one layout in a background thread, into <media>/r-<key>/."""

    def __init__(self, src_path, info, layout, fit, flipbook, out_dir, on_done):
        self.src, self.info, self.layout, self.fit = src_path, info, layout, fit
        self.flipbook = set(flipbook)
        self.out, self.tmp = out_dir, out_dir + ".tmp"
        self.on_done = on_done
        self.progress = 0.0
        self.error = None
        self.cancelled = False
        self.procs = []
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def cancel(self):
        self.cancelled = True
        for p in self.procs:
            try:
                p.kill()
            except OSError:
                pass

    def _run(self):
        try:
            meta = self._render()
            if self.cancelled:
                raise InterruptedError
            os.replace(self.tmp, self.out)
            self.progress = 1.0
            self.on_done(self, meta)
        except InterruptedError:
            shutil.rmtree(self.tmp, ignore_errors=True)
        except Exception as e:  # report to the admin page
            shutil.rmtree(self.tmp, ignore_errors=True)
            self.error = "%s: %s" % (type(e).__name__, e)
            if not self.cancelled:
                self.on_done(self, None)
        finally:
            for p in self.procs:
                try:
                    p.kill()
                except OSError:
                    pass

    def _render(self):
        info, lay = self.info, self.layout
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.makedirs(self.tmp)
        fps = min(info["fps"], MAX_FPS)
        step = max(1, int(round(fps / JPEG_FPS)))
        devs = {}
        for m, (w, h, dpr) in lay.devices.items():
            W, H = clip_size(w, h, dpr)
            devs[m] = {"W": W, "H": H, "css": (w, h), "density": (W / float(w)) / sim_scale(lay.S[m])}

        # Decode at no more resolution than the sharpest device can use.
        sw, sh = info["w"], info["h"]
        A = render.world_to_source(lay.canvas, (sw, sh), self.fit)
        need = max(d["density"] for d in devs.values()) * 1.25
        if A[0, 0] > need:
            f = need / A[0, 0]
            sw, sh = max(2, int(sw * f) // 2 * 2), max(2, int(sh * f) // 2 * 2)
            A = render.world_to_source(lay.canvas, (sw, sh), self.fit)
        for m, d in devs.items():
            w, h = d["css"]
            V = np.diag([w / float(d["W"]), h / float(d["H"]), 1.0])  # clip px -> CSS px
            d["M"] = (A @ lay.S[m] @ V)[:2]

        dec = subprocess.Popen(["ffmpeg", "-nostdin"] + _ff(["-f", info["demux"], "-i", self.src, "-an", "-sn", "-dn",
                                                 "-vf", "fps=%.6f,scale=%d:%d:flags=area,format=bgr24" % (fps, sw, sh),
                                                 "-f", "rawvideo", "pipe:1"]),
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.procs.append(dec)
        log = open(os.path.join(self.tmp, "encode.log"), "wb")
        for m, d in devs.items():
            d["enc"] = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                 "-s", "%dx%d" % (d["W"], d["H"]), "-r", "%.6f" % fps, "-i", "pipe:0",
                 "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "baseline", "-crf", "24",
                 "-maxrate", "6M", "-bufsize", "12M", "-g", str(max(1, int(round(fps)))), "-sc_threshold", "0",
                 "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an",
                 os.path.join(self.tmp, "%d.mp4" % m)],
                stdin=subprocess.PIPE, stderr=log)
            self.procs.append(d["enc"])
            if m in self.flipbook:
                os.makedirs(os.path.join(self.tmp, "j%d" % m))

        audio = None
        if info["audio"]:
            audio = subprocess.Popen(["ffmpeg", "-nostdin"] + _ff(["-f", info["demux"], "-i", self.src, "-vn", "-sn", "-dn",
                                                       "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                                                       "-movflags", "+faststart", os.path.join(self.tmp, "audio.m4a")]),
                                     stderr=log)
            self.procs.append(audio)

        size = sw * sh * 3
        expected = max(1, int(info["dur"] * fps))
        n = jn = 0
        while True:
            if self.cancelled:
                raise InterruptedError
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(sh, sw, 3)
            keep = n % step == 0
            for m, d in devs.items():
                out = cv2.warpAffine(frame, d["M"], (d["W"], d["H"]), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
                d["enc"].stdin.write(out.tobytes())
                if keep and m in self.flipbook:
                    w, h = d["css"]
                    small = cv2.resize(out, (int(w), int(h)), interpolation=cv2.INTER_AREA) if d["W"] > w * 1.5 else out
                    ok, jpg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
                    with open(os.path.join(self.tmp, "j%d" % m, "%d.jpg" % jn), "wb") as f:
                        f.write(jpg.tobytes())
            if keep:
                jn += 1
            n += 1
            self.progress = min(0.99, n / float(expected))
        if n == 0:
            raise ValueError("no frames could be decoded")
        for d in devs.values():
            d["enc"].stdin.close()
        for d in devs.values():
            if d["enc"].wait() != 0:
                raise ValueError("encoding failed (see encode.log)")
        if audio is not None and audio.wait() != 0:
            audio = None  # play without sound rather than fail
        meta = {"frames": n, "fps": fps, "dur": n / fps, "jfps": fps / step, "jn": jn,
                "audio": audio is not None, "size": {str(m): [d["W"], d["H"]] for m, d in devs.items()}}
        with open(os.path.join(self.tmp, "meta.json"), "w") as f:
            json.dump(meta, f)
        return meta


def load_meta(out_dir):
    try:
        with open(os.path.join(out_dir, "meta.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


class HostAudio:
    """Plays one instance's audio on the host's speakers, in step with the wall (via ffplay)."""
    LEAD = 0.12  # seconds ffplay takes to start making sound

    def __init__(self):
        self.lock = threading.Lock()
        self.target = None      # (path, start_s, dur)
        self.proc = None
        self.wake = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def play(self, path, start_s, dur):
        with self.lock:
            t = (path, start_s, dur)
            if t == self.target:
                return
            self.target = t
        self.wake.set()

    def stop(self):
        with self.lock:
            self.target = None
        self.wake.set()

    def _kill(self):
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self.proc = None

    def _run(self):
        while True:
            self.wake.clear()
            with self.lock:
                t = self.target
            self._kill()
            if t is None:
                self.wake.wait()
                continue
            path, start, dur = t
            now = time.time()
            if now < start:
                if self.wake.wait(start - now - self.LEAD if start - now > self.LEAD else 0):
                    continue
                now = time.time()
            pos = ((now - start) + self.LEAD) % dur
            try:
                self.proc = subprocess.Popen(["ffplay", "-hide_banner", "-nodisp", "-autoexit", "-loglevel", "quiet",
                                              "-protocol_whitelist", "file", "-ss", "%.3f" % pos, path],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            except OSError:
                self.wake.wait()
                continue
            # restart at the loop boundary so it stays in step
            self.wake.wait(dur - pos)
