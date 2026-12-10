"""Instances: independent walls, each with its own devices, calibration and content.

An instance is saved as a .zip with two entries:
    instance.json   name, settings, device ids -> marker numbers, screen sizes,
                    and the marker corners found in the calibration photo
    content.jpg     the picture being shown (absent when showing the test pattern)

The calibration photo itself is never saved: the layout is re-solved from the
marker corners, so a saved file doesn't carry a picture of the room.
"""
import io
import json
import math
import re
import time
import zipfile

import cv2
import numpy as np

import calib

FORMAT = 1
MAX_ZIP_BYTES = 64 << 20
MAX_JSON_BYTES = 1 << 20
MAX_CONTENT_BYTES = 48 << 20
ID_RE = re.compile(r"^[0-9a-f]{8}$")
NAME_MAX = 60


def clean_name(name, fallback="instance"):
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(name or "")).strip()[:NAME_MAX]
    return name or fallback


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:NAME_MAX]
    return s or "instance"


class Instance:
    def __init__(self, inst_id, name):
        self.id = inst_id
        self.name = clean_name(name)
        self.members = {}          # device id -> marker number (unique within this instance)
        self.geoms = {}            # marker -> (w, h, dpr), last known, so a layout survives devices being offline
        self.mode = "markers"      # markers | show
        self.content = None        # BGR image, or None for the test pattern
        self.content_jpg = None    # encoded once, for saving
        self.fit = "cover"
        self.quarter_turns = 0
        self.detections = None     # {marker: 4x2 photo corners}
        self.layout = None
        self.photo = None          # only kept in memory, for the debug image
        self.show_ver = 0
        self.prepared = None
        self.frames = {}
        self.debug_jpg = None
        self.preview_png = None

    def free_marker(self):
        used = set(self.members.values())
        for m in range(calib.MAX_MARKERS):
            if m not in used:
                return m
        raise ValueError("instance '%s' is full (%d devices)" % (self.name, calib.MAX_MARKERS))

    def member_geoms(self):
        return {m: g for m, g in self.geoms.items() if m in self.members.values()}

    def resolve(self):
        """Recompute the layout from the saved marker corners. Returns the solve summary."""
        geoms = self.member_geoms()
        det = self.detections or {}
        found = sorted(m for m in geoms if m in det)
        result = {
            "found": [m + 1 for m in found],
            "missing": sorted(m + 1 for m in geoms if m not in det),
            "unregistered": sorted(m + 1 for m in det if m not in geoms),
        }
        self.layout = calib.solve_layout(det, geoms, self.quarter_turns) if found else None
        self.preview_png = None
        return result

    # ---- saving ----

    def to_zip(self):
        doc = {
            "format": FORMAT,
            "app": "iBillboard",
            "saved": int(time.time()),
            "name": self.name,
            "mode": self.mode,
            "fit": self.fit,
            "quarter_turns": self.quarter_turns,
            "devices": {dev: {"marker": m, "geom": list(self.geoms[m]) if m in self.geoms else None}
                        for dev, m in self.members.items()},
            "detections": {str(m): [[float(x), float(y)] for x, y in c]
                           for m, c in (self.detections or {}).items()},
        }
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("instance.json", json.dumps(doc, indent=1))
            if self.content_jpg:
                z.writestr("content.jpg", self.content_jpg)
        return buf.getvalue()


def _num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError("bad number in instance file")
    return v


def load_zip(data, inst_id):
    """Parse and validate a saved instance. Raises ValueError on anything unexpected."""
    if len(data) > MAX_ZIP_BYTES:
        raise ValueError("file too large")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("not a zip file")
    with z:
        infos = {i.filename: i for i in z.infolist()}
        if "instance.json" not in infos:
            raise ValueError("not an iBillboard instance (no instance.json)")
        if infos["instance.json"].file_size > MAX_JSON_BYTES:
            raise ValueError("instance.json too large")
        try:
            doc = json.loads(z.read("instance.json").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("instance.json is not valid JSON")
        content_jpg = None
        if "content.jpg" in infos:
            if infos["content.jpg"].file_size > MAX_CONTENT_BYTES:
                raise ValueError("content.jpg too large")
            content_jpg = z.read("content.jpg")

    if not isinstance(doc, dict) or doc.get("app") != "iBillboard" or doc.get("format") != FORMAT:
        raise ValueError("not an iBillboard instance, or from an incompatible version")

    inst = Instance(inst_id, doc.get("name"))
    inst.mode = doc.get("mode") if doc.get("mode") in ("markers", "show") else "markers"
    inst.fit = doc.get("fit") if doc.get("fit") in ("cover", "contain") else "cover"
    inst.quarter_turns = int(_num(doc.get("quarter_turns", 0), 0, 3))

    devices = doc.get("devices") or {}
    if not isinstance(devices, dict) or len(devices) > calib.MAX_MARKERS:
        raise ValueError("bad device list")
    for dev, info in devices.items():
        if not ID_RE.match(str(dev)) or not isinstance(info, dict):
            raise ValueError("bad device entry")
        m = int(_num(info.get("marker"), 0, calib.MAX_MARKERS - 1))
        if m in inst.members.values():
            raise ValueError("two devices share a marker")
        inst.members[dev] = m
        g = info.get("geom")
        if g is not None:
            if not isinstance(g, list) or len(g) != 3:
                raise ValueError("bad screen size")
            inst.geoms[m] = (int(_num(g[0], 1, 20000)), int(_num(g[1], 1, 20000)), float(_num(g[2], 0.25, 8)))

    det = doc.get("detections") or {}
    if not isinstance(det, dict) or len(det) > calib.MAX_MARKERS:
        raise ValueError("bad detections")
    inst.detections = {}
    for k, corners in det.items():
        m = int(_num(int(k) if str(k).isdigit() else -1, 0, calib.MAX_MARKERS - 1))
        if not isinstance(corners, list) or len(corners) != 4:
            raise ValueError("bad marker corners")
        inst.detections[m] = np.array([[_num(x, -1e6, 1e6), _num(y, -1e6, 1e6)]
                                       for x, y in (c if isinstance(c, list) and len(c) == 2 else (None, None)
                                                    for c in corners)], dtype=np.float64)
    if not inst.detections:
        inst.detections = None

    if content_jpg:
        from PIL import Image
        try:
            w, h = Image.open(io.BytesIO(content_jpg)).size  # reads the header only
        except Exception:
            raise ValueError("content.jpg is not a valid image")
        if w * h > 100_000_000:
            raise ValueError("content.jpg has too many pixels")
        img = cv2.imdecode(np.frombuffer(content_jpg, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("content.jpg is not a valid image")
        inst.content, inst.content_jpg = img, content_jpg
    if inst.detections:
        try:
            inst.resolve()
        except ValueError:
            inst.layout = None
    if inst.layout is None and inst.mode == "show" and inst.content is None:
        inst.mode = "markers"
    return inst
