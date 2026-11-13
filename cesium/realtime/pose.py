"""Pose conventions, bounded reference selection and conservative correction gates."""
from dataclasses import dataclass
import time

import cv2
import numpy as np


@dataclass
class Pose:
    C: np.ndarray
    R: np.ndarray
    H: float = 0.0
    Gs: float = 0.0
    capture_time: float = 0.0
    src: str = "opk"
    gps_accuracy_m: float = 3.0

    def __post_init__(self):
        self.C = np.asarray(self.C, dtype=float)
        self.R = np.asarray(self.R, dtype=float)


@dataclass
class Rel:
    ref: str
    n_matches: int
    n_inl: int
    method: str
    R: object
    t: object = None
    angle_deg: object = None


@dataclass
class Bias:
    dC: np.ndarray
    dR: np.ndarray
    updated_at: float


def R_wc_from_ypr(yaw_deg, pitch_deg, roll_deg):
    """im_to_ground yaw/pitch/roll -> world ENU to camera right/down/forward."""
    y, a, r = np.radians([-yaw_deg, 90.0 + pitch_deg, roll_deg])
    Rz = np.array([[np.cos(y), -np.sin(y), 0], [np.sin(y), np.cos(y), 0], [0, 0, 1]])
    Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
    Ry = np.array([[np.cos(r), 0, np.sin(r)], [0, 1, 0], [-np.sin(r), 0, np.cos(r)]])
    M = Rz @ Rx @ Ry
    return (M @ np.diag([1.0, -1.0, -1.0])).T


def ypr_from_R_wc(R_wc):
    """Inverse on the downward-looking pitch branch (-180, 0 degrees)."""
    right, down, fwd = R_wc[0], R_wc[1], R_wc[2]
    up_img, back = -down, -fwd
    yaw = np.degrees(np.arctan2(up_img[0], up_img[1]))
    pitch = np.degrees(np.arctan2(up_img[2], np.hypot(right[2], back[2]))) - 90.0
    roll = np.degrees(np.arctan2(-right[2], back[2]))
    return yaw, pitch, roll


def wrap180(value):
    return (value + 180.0) % 360.0 - 180.0


def angle(a, b):
    a, b = np.asarray(a), np.asarray(b)
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.degrees(np.arccos(np.clip(np.dot(a, b) / norm, -1.0, 1.0)))) if norm > 0 else float("inf")


def rotation_angle(R):
    return float(np.degrees(np.linalg.norm(cv2.Rodrigues(np.asarray(R, dtype=float))[0])))


def prior_pose(d, ref, ground_alt, last_track_yaw=0.0):
    """Return C, R, height and source. Call only from the OpenSfM worker."""
    g = d["gps"]
    C = np.asarray(ref.to_topocentric(g["latitude"], g["longitude"], g["altitude"]), dtype=float)
    if "opk" in d:
        from opensfm import geometry
        opk = d["opk"]
        R = geometry.rotation_from_opk(*np.radians([opk["omega"], opk["phi"], opk["kappa"]]))
        source = "opk"
    else:
        R = R_wc_from_ypr(last_track_yaw or 0.0, -90.0, 0.0)
        source = "nadir_assumed"
    return C, R, float(C[2] - ground_alt), source


def baseline_ratio(ref, new):
    return float(np.linalg.norm(ref.C[:2] - new.C[:2]) / max(new.H, 1e-6))


def select_candidates(new, done, poses, cfg):
    """Keep the nearest capture time, then useful baselines and adjacent strips."""
    current = poses[new]
    eligible = [im for im in done[-cfg.search_last_n:] if im != new and im in poses]
    if not eligible or cfg.k_candidates <= 0:
        return []
    # Arrival order need not equal capture order. Ties favor the latest arrival.
    previous = min(reversed(eligible), key=lambda im: abs(poses[im].capture_time - current.capture_time))
    out = [previous]
    scored = []
    for im in reversed(eligible):
        other = poses[im]
        baseline = float(np.linalg.norm(other.C[:2] - current.C[:2]))
        if 1.0 - baseline / max(current.Gs, 1e-6) < cfg.min_overlap:
            continue
        ratio = baseline / max(current.H, 1e-6)
        gap = abs(other.capture_time - current.capture_time)
        if cfg.bh_min <= ratio <= cfg.bh_max:
            scored.append((abs(ratio - cfg.bh_target), gap, im))
        elif gap > cfg.strip_gap_s:
            scored.append((ratio + 1.0, gap, im))
    for _, _, im in sorted(scored):
        if len(out) >= cfg.k_candidates:
            break
        if im not in out:
            out.append(im)
    return out


def pose_delta(prior, C, R):
    return {"pos_m": float(np.linalg.norm(np.asarray(C) - prior.C)),
            "dyaw_deg": float(wrap180(ypr_from_R_wc(R)[0] - ypr_from_R_wc(prior.R)[0])),
            "tilt_deg": angle(R[2], prior.R[2])}


def pose_ok(prior, C, R, cfg):
    C, R = np.asarray(C), np.asarray(R)
    if C.shape != (3,) or R.shape != (3, 3) or not np.all(np.isfinite(C)) or not np.all(np.isfinite(R)):
        return False
    if not np.allclose(R @ R.T, np.eye(3), atol=1e-5) or not np.isclose(np.linalg.det(R), 1, atol=1e-5):
        return False
    delta = pose_delta(prior, C, R)
    gps = getattr(prior, "gps_accuracy_m", cfg.gps_accuracy_m)
    tol = max(3 * gps, 0.1 * prior.H)
    return (delta["pos_m"] <= tol and abs(delta["dyaw_deg"]) <= cfg.max_dyaw_deg
            and delta["tilt_deg"] <= cfg.max_tilt_deg)


def _rel_rotation(rel):
    R = np.asarray(rel.R, dtype=float)
    return R if R.shape == (3, 3) else cv2.Rodrigues(R.reshape(3))[0]


def decide(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
    """sfm_window -> relative_chain -> rotation_only -> prior_bias -> prior.

    Every correction, including a cached bias, passes the same pose gate.
    Relative translations have no metric scale: transfer only the reference
    correction to the new GPS center as required by the streaming design.
    """
    now = time.time() if now is None else now
    if win and pose_ok(prior, win["C"], win["R_wc"], cfg):
        return "sfm_window", np.asarray(win["C"]), np.asarray(win["R_wc"])
    priors = {} if priors is None else priors
    usable = sorted((r for r in rel if r.R is not None and r.n_inl >= cfg.min_rel_inliers
                     and r.n_inl / max(r.n_matches, 1) >= getattr(cfg, "min_rel_inlier_ratio", 0.2)),
                    key=lambda r: (r.n_inl, r.n_inl / max(r.n_matches, 1)), reverse=True)
    for r in usable:
        if r.method not in ("5_point", "plane_based") or r.ref not in corrected or r.ref not in priors:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        C = prior.C + corrected[r.ref].C - priors[r.ref].C
        if pose_ok(prior, C, R, cfg):
            return "relative_chain", C, R
    for r in usable:
        if r.method != "rotation_only" or r.ref not in corrected:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        if pose_ok(prior, prior.C, R, cfg):
            return "rotation_only", prior.C.copy(), R
    if bias and 0 <= now - bias.updated_at <= cfg.bias_max_age_s:
        C, R = prior.C + bias.dC, bias.dR @ prior.R
        if pose_ok(prior, C, R, cfg):
            return "prior_bias", C, R
    return "prior", prior.C.copy(), prior.R.copy()


def update_bias(bias, prior, C, R, now=None, alpha=0.3):
    now = time.time() if now is None else now
    dC, dR = np.asarray(C) - prior.C, np.asarray(R) @ prior.R.T
    if bias is not None:
        dC = (1 - alpha) * bias.dC + alpha * dC
        # Interpolate on SO(3); averaging matrix entries would introduce shear.
        step = cv2.Rodrigues(dR @ bias.dR.T)[0]
        dR = cv2.Rodrigues(alpha * step)[0] @ bias.dR
    return Bias(dC, dR, now)
