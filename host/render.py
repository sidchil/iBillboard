"""Cut a source image into per-device frames according to a calibrated Layout."""
import math

import cv2
import numpy as np

from calib import sim_scale, to3


def world_to_source(canvas, src_size, fit):
    """3x3 mapping world units -> source pixels. fit: 'cover' (fill, crop) or 'contain' (letterbox)."""
    cw, ch = canvas
    sw, sh = src_size
    s = min(sw / cw, sh / ch) if fit == "cover" else max(sw / cw, sh / ch)
    return np.array([[s, 0, sw / 2.0 - s * cw / 2.0],
                     [0, s, sh / 2.0 - s * ch / 2.0],
                     [0, 0, 1.0]])


def prepare_source(src, layout, fit):
    """Downscale the source once so no device is sampling from far more pixels
    than it can show (avoids aliasing), and return (image, world->source)."""
    A = world_to_source(layout.canvas, (src.shape[1], src.shape[0]), fit)
    need = max(dpr / sim_scale(layout.S[m]) for m, (_, _, dpr) in layout.devices.items())
    have = A[0, 0]
    if have > need * 1.25:
        f = need * 1.25 / have
        src = cv2.resize(src, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
        A = world_to_source(layout.canvas, (src.shape[1], src.shape[0]), fit)
    return src, A


def device_frame(src, A, layout, m):
    """Render device m's full-screen frame (device pixels)."""
    w, h, dpr = layout.devices[m]
    W, H = int(round(w * dpr)), int(round(h * dpr))
    D = np.diag([1.0 / dpr, 1.0 / dpr, 1.0])  # device px -> CSS px
    M = (A @ layout.S[m] @ D)[:2]             # device px -> source px
    return cv2.warpAffine(src, M, (W, H), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))


def test_pattern(canvas, long_side=2400):
    """A pattern that makes misalignment obvious: grid, circles, diagonals."""
    cw, ch = canvas
    f = long_side / max(cw, ch)
    W, H = int(cw * f), int(ch * f)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    img = np.zeros((H, W, 3), np.uint8)
    img[..., 0] = (255 * xx / W).astype(np.uint8)
    img[..., 1] = (255 * yy / H).astype(np.uint8)
    img[..., 2] = (255 * (1 - xx / W)).astype(np.uint8)
    img = (img * 0.55).astype(np.uint8)
    step = 50 * f  # grid every 50 world units (~50 CSS px)
    lw = max(2, int(f * 3))
    for i in range(int(W / step) + 1):
        cv2.line(img, (int(i * step), 0), (int(i * step), H), (220, 220, 220), lw)
    for j in range(int(H / step) + 1):
        cv2.line(img, (0, int(j * step)), (W, int(j * step)), (220, 220, 220), lw)
    cx, cy = W // 2, H // 2
    for r in range(int(step), int(math.hypot(W, H) / 2), int(step * 2)):
        cv2.circle(img, (cx, cy), r, (0, 255, 255), lw * 2, cv2.LINE_AA)
    cv2.line(img, (0, 0), (W, H), (255, 80, 255), lw * 3, cv2.LINE_AA)
    cv2.line(img, (W, 0), (0, H), (255, 80, 255), lw * 3, cv2.LINE_AA)
    fs = W / 700.0
    text = "iBillboard"
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, fs, int(fs * 3))
    cv2.putText(img, text, ((W - tw) // 2, (H + th) // 2), cv2.FONT_HERSHEY_DUPLEX, fs,
                (255, 255, 255), int(fs * 3), cv2.LINE_AA)
    return img


def encode_jpeg(img, quality=88):
    # Baseline (non-progressive) JPEG: decodes on iOS 3.
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes()


def encode_png(img):
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()
