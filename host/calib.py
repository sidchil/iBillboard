"""Marker rendering, marker detection, and photo-based layout solving.

Every device shows one ArUco marker at a position known exactly in its own
screen coordinates (CSS px).  One photo of the whole wall gives, per device,
the four marker corners in the photo.  All screens lie on one plane, so

    photo_point = G * S_i * screen_point

where S_i is a similarity (rotation, uniform scale, translation) placing device
i's screen on the wall plane ("world"), and G is one homography from the wall
plane to the photo (the camera's perspective).  We solve G and every S_i by
alternating least squares.  Physical size differences between devices (e.g. an
iPad's CSS px is larger than an iPhone's) fall out of the photo automatically;
no device-model database is needed.
"""
import math

import cv2
import numpy as np

ARUCO_DICT_ID = cv2.aruco.DICT_4X4_50  # few, chunky cells: detects well when small in the photo
MAX_MARKERS = 50
MARKER_FRACTION = 0.8  # marker side as a fraction of the screen's short side


def aruco_dict():
    return cv2.aruco.getPredefinedDictionary(ARUCO_DICT_ID)


# ---------------------------------------------------------------- geometry ---

def marker_px(w, h, dpr):
    """Marker placement in device pixels: (x0, y0, side), all integers."""
    W, H = int(round(w * dpr)), int(round(h * dpr))
    side = int(MARKER_FRACTION * min(W, H))
    return (W - side) // 2, (H - side) // 2, side


def marker_corners_css(w, h, dpr):
    """Marker corners (TL, TR, BR, BL) in CSS px, matching ArUco's corner order."""
    x, y, s = marker_px(w, h, dpr)
    pts = np.array([[x, y], [x + s, y], [x + s, y + s], [x, y + s]], np.float64)
    return pts / dpr


def viewport_corners_css(w, h):
    return np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float64)


def to3(m):
    """2x3 affine -> 3x3."""
    return np.vstack([m, [0.0, 0.0, 1.0]])


def apply_h(H, pts):
    pts = np.asarray(pts, np.float64).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, H).reshape(-1, 2)


def fit_similarity(src, dst):
    """Least-squares similarity (no reflection) mapping src -> dst. Returns 3x3."""
    ms, md = src.mean(0), dst.mean(0)
    za = (src[:, 0] - ms[0]) + 1j * (src[:, 1] - ms[1])
    zb = (dst[:, 0] - md[0]) + 1j * (dst[:, 1] - md[1])
    k = np.vdot(za, zb) / np.vdot(za, za)  # complex scale*rotation
    t = (md[0] + 1j * md[1]) - k * (ms[0] + 1j * ms[1])
    return np.array([[k.real, -k.imag, t.real],
                     [k.imag, k.real, t.imag],
                     [0.0, 0.0, 1.0]])


def sim_scale(S):
    return math.sqrt(abs(np.linalg.det(S[:2, :2])))


def rot(theta):
    c, s = math.cos(theta), math.sin(theta)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


# ----------------------------------------------------------------- markers ---

def render_marker(marker_id, w, h, dpr, label=None):
    """Full-screen calibration image (grayscale, device pixels)."""
    W, H = int(round(w * dpr)), int(round(h * dpr))
    img = np.full((H, W), 255, np.uint8)
    x, y, s = marker_px(w, h, dpr)
    img[y:y + s, x:x + s] = cv2.aruco.generateImageMarker(aruco_dict(), marker_id, s)
    if label:
        # Small label in the bottom margin, outside the marker's quiet zone.
        margin = H - (y + s)
        scale = max(0.4, min(W, H) / 900.0)
        th = max(1, int(round(scale * 2)))
        (tw, tht), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, scale, th)
        if margin > tht * 2:
            cv2.putText(img, label, ((W - tw) // 2, H - (margin - tht) // 2),
                        cv2.FONT_HERSHEY_SIMPLEX, scale, 120, th, cv2.LINE_AA)
    return img


def detect(photo_bgr):
    """Detect markers. Returns {marker_id: 4x2 corners in photo px}."""
    gray = cv2.cvtColor(photo_bgr, cv2.COLOR_BGR2GRAY) if photo_bgr.ndim == 3 else photo_bgr
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    det = cv2.aruco.ArucoDetector(aruco_dict(), params)
    corners, ids, _ = det.detectMarkers(gray)
    out = {}
    if ids is not None:
        for c, i in zip(corners, ids.flatten()):
            c = c.reshape(4, 2).astype(np.float64)
            i = int(i)
            if i not in out or cv2.contourArea(c.astype(np.float32)) > cv2.contourArea(out[i].astype(np.float32)):
                out[i] = c
    return out


# ------------------------------------------------------------------ solver ---

class Layout:
    """Result of calibration.

    S[m]    3x3: device m's CSS px -> world units (world ~= a typical CSS px)
    G       3x3: world -> photo px
    canvas  (width, height) of the world bounding box of all screens
    rms[m]  reprojection error in photo px
    devices {m: (w, h, dpr)} the screen geometry calibrated against
    """

    def __init__(self, S, G, canvas, rms, devices):
        self.S, self.G, self.canvas, self.rms, self.devices = S, G, canvas, rms, devices

    def screen_quad_world(self, m):
        w, h, _ = self.devices[m]
        return apply_h(self.S[m], viewport_corners_css(w, h))

    def to_json(self):
        return {
            "canvas": [round(self.canvas[0], 1), round(self.canvas[1], 1)],
            "devices": {
                str(m): {
                    "quad": [[round(x, 1), round(y, 1)] for x, y in self.screen_quad_world(m)],
                    "scale": round(sim_scale(self.S[m]), 4),
                    "angle_deg": round(math.degrees(math.atan2(self.S[m][1, 0], self.S[m][0, 0])), 2),
                    "rms_px": round(self.rms[m], 2),
                } for m in self.S
            },
        }


def solve_layout(detections, devices, quarter_turns=0, iters=30):
    """detections: {m: 4x2 photo corners}; devices: {m: (w, h, dpr)}."""
    found = sorted(m for m in devices if m in detections)
    if not found:
        raise ValueError("no registered device's marker was found in the photo")
    P = {m: marker_corners_css(*devices[m]) for m in found}
    Q = {m: detections[m] for m in found}

    # Start with the world = the largest-looking marker's screen plane.
    ref = max(found, key=lambda m: cv2.contourArea(Q[m].astype(np.float32)))
    G = cv2.getPerspectiveTransform(P[ref].astype(np.float32), Q[ref].astype(np.float32)).astype(np.float64)
    allQ = np.vstack([Q[m] for m in found])
    S = {}
    for _ in range(iters):
        Ginv = np.linalg.inv(G)
        S = {m: fit_similarity(P[m], apply_h(Ginv, Q[m])) for m in found}
        W = np.vstack([apply_h(S[m], P[m]) for m in found])
        Gn, _ = cv2.findHomography(W, allQ, 0)
        if Gn is None:
            break
        G = Gn / Gn[2, 2]

    # Fix the gauge: unit = median device CSS px; "up" = up in the photo
    # (plus optional user quarter turns); origin = top-left of the bounding box.
    k = float(np.median([sim_scale(S[m]) for m in found]))
    allW = np.vstack([apply_h(S[m], P[m]) for m in found])
    c = allW.mean(0)
    pc = apply_h(G, [c, c + [1.0, 0.0]])
    theta = math.atan2(pc[1, 1] - pc[0, 1], pc[1, 0] - pc[0, 0])
    T = rot(quarter_turns * math.pi / 2) @ rot(theta) @ np.diag([1 / k, 1 / k, 1.0])
    S = {m: T @ S[m] for m in found}
    quads = np.vstack([apply_h(S[m], viewport_corners_css(*devices[m][:2])) for m in found])
    mn, mx = quads.min(0), quads.max(0)
    T2 = np.array([[1.0, 0, -mn[0]], [0, 1.0, -mn[1]], [0, 0, 1.0]])
    S = {m: T2 @ S[m] for m in found}
    G = G @ np.linalg.inv(T2 @ T)

    rms = {}
    for m in found:
        err = apply_h(G, apply_h(S[m], P[m])) - Q[m]
        rms[m] = float(np.sqrt((err ** 2).sum(1).mean()))
    return Layout(S, G, (float(mx[0] - mn[0]), float(mx[1] - mn[1])), rms,
                  {m: devices[m] for m in found})


# ----------------------------------------------------------------- visuals ---

def debug_image(photo_bgr, detections, layout, max_side=1600):
    """Photo annotated with detected markers (green) and solved screen outlines (magenta)."""
    img = photo_bgr.copy()
    s = max(img.shape[:2])
    lw = max(2, s // 600)
    for m, q in detections.items():
        cv2.polylines(img, [q.astype(np.int32)], True, (0, 255, 0), lw)
    if layout is not None:
        for m in layout.S:
            quad = apply_h(layout.G, layout.screen_quad_world(m))
            cv2.polylines(img, [quad.astype(np.int32)], True, (255, 0, 255), lw)
            cx, cy = quad.mean(0)
            cv2.putText(img, "#%d" % (m + 1), (int(cx) - lw * 10, int(cy)), cv2.FONT_HERSHEY_SIMPLEX,
                        lw * 0.8, (0, 0, 255), lw, cv2.LINE_AA)
    f = max_side / float(s)
    if f < 1:
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return img


def preview_image(layout, width=900):
    """Top-down diagram of the solved layout."""
    cw, ch = layout.canvas
    f = (width - 40) / max(cw, 1.0)
    H = int(ch * f) + 40
    img = np.full((H, width, 3), 32, np.uint8)
    for m in layout.S:
        q = layout.screen_quad_world(m) * f + 20
        cv2.fillPoly(img, [q.astype(np.int32)], (70, 70, 70))
        cv2.polylines(img, [q.astype(np.int32)], True, (0, 200, 255), 2)
        # Mark each screen's own top edge so rotations are visible.
        cv2.line(img, tuple(q[0].astype(int)), tuple(q[1].astype(int)), (0, 255, 0), 4)
        cx, cy = q.mean(0)
        cv2.putText(img, "#%d" % (m + 1), (int(cx) - 14, int(cy) + 6), cv2.FONT_HERSHEY_SIMPLEX,
                    0.7, (255, 255, 255), 2, cv2.LINE_AA)
    return img
