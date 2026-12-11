"""Screen mirroring: runs mirror/ibb-mirror (a small Swift helper) to capture a screen of this
Mac, either a new virtual display sized to the wall or one that already exists, and keeps
the newest frame for the devices to pull. Each device asks for its next frame when it has
shown the last, so a slow device simply gets fewer frames and never falls behind."""
import json
import os
import subprocess
import sys
import threading

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "mirror")
HELPER = os.path.join(DIR, "ibb-mirror")
LONG_SIDE = 1920   # pixels on the long side of the virtual display and of the capture
MIN_SIDE = 240


def available():
    return sys.platform == "darwin" and os.path.exists(os.path.join(DIR, "main.swift"))


def ensure_helper():
    """Build the helper the first time, or again when its source is newer than the binary."""
    srcs = [os.path.join(DIR, f) for f in ("main.swift", "VirtualDisplay.h")]
    if os.path.exists(HELPER) and os.path.getmtime(HELPER) >= max(os.path.getmtime(s) for s in srcs):
        return
    r = subprocess.run([os.path.join(DIR, "build.sh")], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not os.path.exists(HELPER):
        raise RuntimeError("could not build the mirroring helper (needs Xcode's command line tools): "
                           + (r.stderr or r.stdout).strip()[-300:])


def screens():
    ensure_helper()
    r = subprocess.run([HELPER, "list"], capture_output=True, text=True, timeout=20)
    out = []
    for line in r.stdout.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return [s for s in out if not s.get("ibb")]  # never offer our own virtual display


def sizes_for(canvas):
    """Virtual display size (even numbers, the wall's shape) for a canvas of (w, h)."""
    cw, ch = canvas
    f = LONG_SIDE / float(max(cw, ch))
    w, h = max(MIN_SIDE, int(cw * f)), max(MIN_SIDE, int(ch * f))
    return w // 2 * 2, h // 2 * 2


class Mirror:
    def __init__(self, source, canvas, fps):
        """source: "virtual", or a display id (int) to capture an existing screen."""
        ensure_helper()
        self.source, self.fps = source, fps
        self.cv = threading.Condition()
        self.frame, self.seq = None, 0
        self.error, self.display, self.capturing = None, None, False
        self.stopped = False
        if source == "virtual":
            w, h = sizes_for(canvas)
            args = ["virtual", str(w), str(h), str(fps), str(w), str(h)]
            self.size = (w, h)
        else:
            scr = next((s for s in screens() if s["id"] == source), None)
            if scr is None:
                raise ValueError("that screen isn't connected any more")
            f = min(1.0, LONG_SIDE / float(max(scr["w"], scr["h"])))
            w, h = int(scr["w"] * f) // 2 * 2, int(scr["h"] * f) // 2 * 2
            args = ["display", str(source), str(fps), str(w), str(h)]
            self.size = (w, h)
        self.proc = subprocess.Popen([HELPER] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._frames, daemon=True).start()
        threading.Thread(target=self._status, daemon=True).start()

    def _read(self, n):
        buf = bytearray(n)
        view, got = memoryview(buf), 0
        while got < n:
            k = self.proc.stdout.readinto(view[got:])
            if not k:
                return None
            got += k
        return buf

    def _frames(self):
        while True:
            head = self._read(12)
            if head is None or head[:4] != b"IBBF":
                break
            w, h = int.from_bytes(head[4:8], "little"), int.from_bytes(head[8:12], "little")
            if not (0 < w <= 8192 and 0 < h <= 8192):
                break
            data = self._read(w * h * 4)
            if data is None:
                break
            img = np.frombuffer(data, np.uint8).reshape(h, w, 4)[:, :, :3]
            with self.cv:
                self.frame, self.seq = img, self.seq + 1
                self.cv.notify_all()
        with self.cv:
            self.stopped = True
            self.cv.notify_all()

    def _status(self):
        for line in self.proc.stderr:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            with self.cv:
                if "error" in msg:
                    self.error = msg["error"]
                if "display" in msg:
                    self.display = msg["display"]
                if msg.get("capturing"):
                    self.capturing = True
                self.cv.notify_all()

    def next(self, after, timeout=2.0):
        """The newest frame once it is newer than seq `after`: (seq, image) or (after, None)."""
        with self.cv:
            self.cv.wait_for(lambda: self.seq > after or self.stopped, timeout)
            if self.seq > after and self.frame is not None:
                return self.seq, self.frame
            return after, None

    def info(self):
        with self.cv:
            return {"source": self.source, "size": self.size, "fps": self.fps, "capturing": self.capturing,
                    "frames": self.seq,
                    "error": self.error or ("the capture stopped" if self.stopped and not self.error else None)}

    def stop(self):
        try:
            self.proc.stdin.close()  # the helper exits when this closes, removing the virtual display
            self.proc.wait(3)
        except Exception:
            self.proc.kill()
