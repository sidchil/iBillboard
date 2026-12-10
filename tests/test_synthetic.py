"""End-to-end check of calibration + rendering without real devices.

Builds a fake "table" with screens of mixed sizes/densities placed with gaps and
rotations (in mm), photographs it through a perspective warp with blur and noise,
then checks that the solved layout matches the truth and that the rendered
frames line up.  Run:  .venv/bin/python tests/test_synthetic.py [outdir]
"""
import math
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host"))
import calib  # noqa: E402
import render  # noqa: E402

# (name, css w, css h, dpr, css px per mm)
MODELS = {
    "iphone3g": (320, 480, 1, 163 / 25.4),
    "iphone4s": (320, 480, 2, 163 / 25.4),
    "iphone5": (320, 568, 2, 163 / 25.4),
    "iphone6s": (375, 667, 2, 163 / 25.4),
    "ipadair": (768, 1024, 2, 132 / 25.4),
    "ipadmini7": (744, 1133, 2, 163 / 25.4),
    "iphone15pro": (393, 852, 3, 153 / 25.4),
}
# model, x mm, y mm, rotation deg (position = screen's top-left corner on the table)
PLACEMENT = [
    ("iphone3g", 20, 20, 0), ("iphone4s", 85, 22, 1.5), ("iphone5", 150, 20, -1),
    ("ipadair", 215, 15, 0), ("iphone6s", 20, 115, 0), ("iphone15pro", 95, 112, 2),
    ("ipadmini7", 175, 345, -90), ("iphone4s", 455, 15, 90),
]
PX_PER_MM = 6.0


def build_scene():
    devices, truth = {}, {}
    table_w, table_h = 600, 360
    scene = np.full((int(table_h * PX_PER_MM), int(table_w * PX_PER_MM), 3), (60, 90, 120), np.uint8)
    for m, (name, x, y, deg) in enumerate(PLACEMENT):
        w, h, dpr, ppmm = MODELS[name]
        devices[m] = (w, h, dpr)
        # CSS px -> table mm
        S = np.array([[1, 0, x], [0, 1, y], [0, 0, 1.0]]) @ calib.rot(math.radians(deg)) @ np.diag([1 / ppmm, 1 / ppmm, 1])
        truth[m] = S
        # bezel
        bez = calib.apply_h(S, [[-12, -40], [w + 12, -40], [w + 12, h + 40], [-12, h + 40]]) * PX_PER_MM
        cv2.fillPoly(scene, [bez.astype(np.int32)], (25, 25, 25))
        screen = cv2.cvtColor(calib.render_marker(m, w, h, dpr, "#%d" % (m + 1)), cv2.COLOR_GRAY2BGR)
        M = (np.diag([PX_PER_MM, PX_PER_MM, 1]) @ S @ np.diag([1 / dpr, 1 / dpr, 1]))[:2]
        mask = cv2.warpAffine(np.full(screen.shape[:2], 255, np.uint8), M, scene.shape[1::-1])
        warped = cv2.warpAffine(screen, M, scene.shape[1::-1])
        scene[mask > 128] = warped[mask > 128]
    return scene, devices, truth


def photograph(scene):
    h, w = scene.shape[:2]
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[300, 250], [3700, 120], [3900, 2900], [150, 2700]])  # oblique shot
    H = cv2.getPerspectiveTransform(src, dst)
    photo = cv2.warpPerspective(scene, H, (4032, 3024), borderValue=(40, 40, 40))
    photo = cv2.GaussianBlur(photo, (0, 0), 1.2)
    noise = np.random.default_rng(1).normal(0, 6, photo.shape)
    return np.clip(photo + noise, 0, 255).astype(np.uint8)


def main(outdir):
    os.makedirs(outdir, exist_ok=True)
    scene, devices, truth = build_scene()
    photo = photograph(scene)
    cv2.imwrite(os.path.join(outdir, "photo.jpg"), photo)

    det = calib.detect(photo)
    missing = sorted(set(devices) - set(det))
    assert not missing, "markers not detected: %s" % missing
    layout = calib.solve_layout(det, devices)

    # Compare solved vs true screen corners, up to one global similarity (world units are arbitrary).
    solved = np.vstack([layout.screen_quad_world(m) for m in sorted(devices)])
    true = np.vstack([calib.apply_h(truth[m], calib.viewport_corners_css(*devices[m][:2])) for m in sorted(devices)])
    T = calib.fit_similarity(solved, true)
    err_mm = np.linalg.norm(calib.apply_h(T, solved) - true, axis=1)
    print("devices: %d  detected: %d" % (len(devices), len(det)))
    print("screen-corner error vs truth: mean %.2f mm, max %.2f mm" % (err_mm.mean(), err_mm.max()))
    print("reprojection rms (photo px):", {m + 1: round(v, 2) for m, v in layout.rms.items()})
    assert err_mm.max() < 2.0, "layout error too large"

    # Render the test pattern, put every frame back on the table, and save for eyeballing.
    pattern = render.test_pattern(layout.canvas)
    src, A = render.prepare_source(pattern, layout, "cover")
    recon = scene.copy()
    for m in sorted(devices):
        frame = render.device_frame(src, A, layout, m)
        w, h, dpr = devices[m]
        M = (np.diag([PX_PER_MM, PX_PER_MM, 1]) @ truth[m] @ np.diag([1 / dpr, 1 / dpr, 1]))[:2]
        mask = cv2.warpAffine(np.full(frame.shape[:2], 255, np.uint8), M, scene.shape[1::-1])
        warped = cv2.warpAffine(frame, M, scene.shape[1::-1])
        recon[mask > 128] = warped[mask > 128]
    cv2.imwrite(os.path.join(outdir, "reconstructed.jpg"), recon)
    cv2.imwrite(os.path.join(outdir, "debug.jpg"), calib.debug_image(photo, det, layout))
    cv2.imwrite(os.path.join(outdir, "preview.png"), calib.preview_image(layout))
    print("PASS — images in", os.path.abspath(outdir))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "test_out")
