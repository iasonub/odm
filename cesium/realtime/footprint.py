"""Planar ENU footprints and bounded north-up geographic RGBA overlays."""
from pathlib import Path

import cv2
import numpy as np

from output.img2kml import im_to_ground_checked
from .pose import ypr_from_R_wc

ORDER = ("ul", "ur", "lr", "ll")


class FootprintError(ValueError):
    pass


def polygon_area(points):
    p = np.asarray([points[k] for k in ORDER] if isinstance(points, dict) else points, dtype=float)
    return abs(float(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1)))) / 2


def is_convex(points):
    p = np.asarray([points[k] for k in ORDER] if isinstance(points, dict) else points, dtype=float)
    d = np.roll(p, -1, axis=0) - p
    cross = d[:, 0] * np.roll(d[:, 1], -1) - d[:, 1] * np.roll(d[:, 0], -1)
    return bool(np.all(cross > 1e-10) or np.all(cross < -1e-10))


def footprint_enu(R_wc, C, ground_alt, fp, W, H, cfg):
    R_wc, C = np.asarray(R_wc), np.asarray(C)
    h = C[2] - ground_alt
    if not np.isfinite(h) or h <= cfg.min_agl_m:
        raise FootprintError("agl")
    if not np.isfinite(fp) or fp <= 0 or W <= 0 or H <= 0:
        raise FootprintError("camera")
    yaw, pitch, roll = ypr_from_R_wc(R_wc)
    out = {}
    corners = {"ul": (-W / 2, H / 2), "ur": (W / 2, H / 2),
               "lr": (W / 2, -H / 2), "ll": (-W / 2, -H / 2)}
    for key, (xp, yp) in corners.items():
        ray = R_wc.T @ np.array([xp, -yp, fp])
        depression = -ray[2] / np.linalg.norm(ray)
        if not np.isfinite(depression) or depression < np.sin(np.radians(cfg.min_ray_depression_deg)):
            raise FootprintError("ray_not_downward")
        xy = im_to_ground_checked(xp, yp, pitch, roll, yaw, x_cam=C[0], y_cam=C[1], h_cam=h, fp=fp)
        if xy is None:
            raise FootprintError("denom")
        out[key] = xy
    if max(np.hypot(x - C[0], y - C[1]) for x, y in out.values()) > cfg.max_range_factor * h:
        raise FootprintError("too_large")
    if polygon_area(out) < 1 or not is_convex(out):
        raise FootprintError("degenerate")
    return out


def downscale_long_side(img, max_side):
    if img is None or img.size == 0:
        raise FootprintError("empty_image")
    h, w = img.shape[:2]
    scale = min(1.0, float(max_side) / max(w, h))
    if scale == 1:
        return img
    return cv2.resize(img, (max(2, round(w * scale)), max(2, round(h * scale))), interpolation=cv2.INTER_AREA)


def warp_to_geographic(img, ll, max_side):
    """ll uses (latitude, longitude). Pixel centers map consistently at all corners."""
    coords = np.asarray([ll[k][:2] for k in ORDER], dtype=float)
    if max_side < 2 or not np.all(np.isfinite(coords)):
        raise FootprintError("geographic_bounds")
    s, w = coords.min(axis=0)
    n, e = coords.max(axis=0)
    c = np.cos(np.radians((s + n) / 2))
    if e <= w or n <= s or e - w > 180 or c <= 1e-6 or np.max(np.abs(coords[:, 0])) >= 90:
        raise FootprintError("geographic_bounds")
    wm, hm = (e - w) * c * 111320.0, (n - s) * 110540.0
    scale = float(max_side) / max(wm, hm)
    Wo, Ho = max(2, round(wm * scale)), max(2, round(hm * scale))
    small = downscale_long_side(img, int(max_side * 1.5))
    hs, ws = small.shape[:2]
    if min(hs, ws) < 2:
        raise FootprintError("empty_image")
    src = np.float32([[0, 0], [ws - 1, 0], [ws - 1, hs - 1], [0, hs - 1]])
    dst = np.float32([[(ll[q][1] - w) / (e - w) * (Wo - 1),
                       (n - ll[q][0]) / (n - s) * (Ho - 1)] for q in ORDER])
    if not is_convex(dst) or polygon_area(dst) < 1:
        raise FootprintError("degenerate")
    if small.ndim == 2:
        rgba = cv2.cvtColor(small, cv2.COLOR_GRAY2BGRA)
    elif small.shape[2] == 4:
        rgba = small
    else:
        rgba = cv2.cvtColor(small, cv2.COLOR_BGR2BGRA)
    transform = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(rgba, transform, (Wo, Ho), borderMode=cv2.BORDER_CONSTANT,
                              borderValue=(0, 0, 0, 0))
    return out, (float(w), float(s), float(e), float(n)), (Wo, Ho)


def read_image(path):
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise FootprintError("decode")
    return image


def write_png(path, image):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise FootprintError("encode")
    encoded.tofile(str(path))
    return path
