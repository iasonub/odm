"""Pose conventions, bounded reference selection and conservative correction gates."""
from dataclasses import dataclass
import time

import cv2
import numpy as np

from .pair_geometry import seam_closing_ground, seam_error

PRIOR_LIKE = ("waiting_scale", "prior", "prior_bias", "prior_backlog")
GEOREFERENCED = ("sfm_window", "pair_aligned", "pair_similarity", "ba_window")


def is_georeferenced(status):
    """True when the attitude comes from image geometry + GPS, not from a guess or a chain of guesses."""
    return isinstance(status, str) and (status in GEOREFERENCED or status.endswith("_ref"))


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
    geom: object = None      # pair_geometry result (dict) or None; never serialised
    b_ref: object = None     # inlier bearings in the reference / new image, (N, 3)
    b_new: object = None
    i_ref: object = None     # matching OpenSfM feature IDs, valid only within this DataSet
    i_new: object = None
    chain: bool = False      # nearest capture-time reference within the same strip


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
    return C, R, (float(C[2] - ground_alt) if ground_alt is not None else 0.0), source


def baseline_ratio(ref, new):
    return float(np.linalg.norm(ref.C[:2] - new.C[:2]) / max(new.H, 1e-6))


def overlap_fraction(delta_en, yaw_deg, gx, gy):
    """Area overlap of two equal footprints whose centres differ by delta_en (east, north).

    gx / gy are the ground sizes along the image x (width) / y (height) axes and yaw is the
    azimuth of the image-up axis, so forward and side overlap use the correct side of the frame.
    """
    y = np.radians(yaw_deg)
    up = np.array([np.sin(y), np.cos(y)])
    right = np.array([np.cos(y), -np.sin(y)])
    ox = max(0.0, 1.0 - abs(float(delta_en @ right)) / max(gx, 1e-6))
    oy = max(0.0, 1.0 - abs(float(delta_en @ up)) / max(gy, 1e-6))
    return ox * oy


def select_candidates(new, done, poses, cfg, footprint=None, yaw_deg=None):
    """Keep the nearest capture time, then frames that really overlap.

    footprint = (agl, gx, gy) in metres for the CURRENT ground estimate, or None while the scale is
    unknown. With an unknown scale nothing is excluded on the basis of a guessed footprint: the
    nearest frames are matched and the matcher decides. yaw_deg is the image-up azimuth when it is
    trustworthy (aligned neighbour or attitude metadata), else None.
    """
    current = poses[new]
    eligible = [im for im in done[-cfg.search_last_n:] if im != new and im in poses]
    if not eligible or cfg.k_candidates <= 0:
        return []
    # Arrival order need not equal capture order. Ties favor the latest arrival.
    previous = min(reversed(eligible), key=lambda im: abs(poses[im].capture_time - current.capture_time))
    out, scored = [previous], []
    for im in reversed(eligible):
        if im == previous:
            continue
        delta = poses[im].C[:2] - current.C[:2]
        baseline = float(np.linalg.norm(delta))
        if footprint is None:
            if baseline <= cfg.unknown_scale_max_dist_m:
                scored.append(((1, baseline), im))
            continue
        agl, gx, gy = footprint
        if yaw_deg is None:
            overlap = max(0.0, 1.0 - baseline / max(gx, gy, 1e-6))
        else:
            overlap = overlap_fraction(delta, yaw_deg, gx, gy)
        if overlap < cfg.min_overlap:
            continue
        ratio = baseline / max(agl, 1e-6)
        scored.append(((0 if cfg.bh_min <= ratio <= cfg.bh_max else 1, abs(ratio - cfg.bh_target)), im))
    for _, im in sorted(scored, key=lambda item: item[0]):
        if len(out) >= cfg.k_candidates:
            break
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


def absolute_pose_ok(C, R, cfg):
    """Gate for a pose that does not lean on the prior attitude: valid rotation, near-nadir."""
    C, R = np.asarray(C), np.asarray(R)
    if C.shape != (3,) or R.shape != (3, 3) or not np.all(np.isfinite(C)) or not np.all(np.isfinite(R)):
        return False
    if not np.allclose(R @ R.T, np.eye(3), atol=1e-5) or not np.isclose(np.linalg.det(R), 1, atol=1e-5):
        return False
    return angle(R[2], [0.0, 0.0, -1.0]) <= cfg.max_abs_tilt_deg


def _gate(prior, C, R, cfg):
    # With real attitude metadata the prior is evidence, so keep the conservative comparison.
    # Without it the prior heading/tilt is only "nadir + track direction": comparing against that
    # guess would reject correct solutions (crab angle, hard-mounted tilted camera, first frame).
    return pose_ok(prior, C, R, cfg) if prior.src == "opk" else absolute_pose_ok(C, R, cfg)


def decide_ex(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
    """sfm_window -> pair_aligned -> pair_similarity -> relative_chain -> rotation_only -> prior_bias -> prior.

    Returns (status, C, R, used_rel). used_rel is the Rel whose matches justify the pose (None for
    prior-like results); the caller uses its inlier bearings for the seam-closing ground estimate.
    """
    now = time.time() if now is None else now
    with_bearings = sorted((r for r in rel if r.b_ref is not None and r.method in ("5_point", "plane_based", "homography")),
                           key=lambda r: r.n_inl, reverse=True)
    if win and _gate(prior, win["C"], win["R_wc"], cfg):
        return "sfm_window", np.asarray(win["C"]), np.asarray(win["R_wc"]), (with_bearings[0] if with_bearings else None)
    # Georeferenced pair: attitude from relative orientation + the two GPS fixes; the position stays on
    # GPS. Prefer the admissible pair closest in capture time: every image is then oriented in the same
    # role (as the NEW image of the pair with its predecessor), so a systematic bias of the relative
    # orientation (e.g. un-modelled lens distortion) cancels between neighbouring tiles.
    priors = {} if priors is None else priors
    def _time_gap(r):
        return abs(priors[r.ref].capture_time - prior.capture_time) if r.ref in priors else float("inf")
    geoms = sorted((r for r in rel if isinstance(r.geom, dict) and r.geom.get("ok")),
                   key=lambda r: (_time_gap(r), -r.n_inl))
    for r in geoms:
        if r.geom.get("solver") == "similarity":
            status, R = "pair_similarity", R_wc_from_ypr(r.geom["yaw_new"], -90.0, 0.0)
        else:
            status, R = "pair_aligned", np.asarray(r.geom["R_wc_new"], dtype=float)
        C = prior.C.copy()
        if _gate(prior, C, R, cfg):
            return status, C, R, r
    usable = sorted((r for r in rel if r.R is not None and r.n_inl >= cfg.min_rel_inliers
                     and r.n_inl / max(r.n_matches, 1) >= getattr(cfg, "min_rel_inlier_ratio", 0.2)),
                    key=lambda r: (r.n_inl, r.n_inl / max(r.n_matches, 1)), reverse=True)
    for r in usable:
        if r.method not in ("5_point", "plane_based") or r.ref not in corrected or r.ref not in priors:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        C = prior.C + corrected[r.ref].C - priors[r.ref].C
        if _gate(prior, C, R, cfg):
            return "relative_chain", C, R, r
    for r in usable:
        if r.method != "rotation_only" or r.ref not in corrected:
            continue
        R = _rel_rotation(r) @ corrected[r.ref].R
        if _gate(prior, prior.C, R, cfg):
            return "rotation_only", prior.C.copy(), R, None
    if bias and 0 <= now - bias.updated_at <= cfg.bias_max_age_s:
        C, R = prior.C + bias.dC, bias.dR @ prior.R
        if _gate(prior, C, R, cfg):
            return "prior_bias", C, R, None
    return "prior", prior.C.copy(), prior.R.copy(), None


def decide(prior, win, rel, bias, corrected, cfg, priors=None, now=None):
    """Backward-compatible wrapper: (status, C, R)."""
    return decide_ex(prior, win, rel, bias, corrected, cfg, priors=priors, now=now)[:3]


def _pair_ref_rotation(geom):
    if geom.get("solver") == "similarity":
        return R_wc_from_ypr(geom["yaw_ref"], -90.0, 0.0)
    return np.asarray(geom["R_wc_ref"], dtype=float)


def settle_pair(status, C, R, used, rels, corrected, priors, statuses, ground, cfg):
    """Bookkeeping after decide_ex() for a georeferenced result. Pure (no I/O), so it is unit-tested.

    1. Every matched reference that is not georeferenced yet (still on its prior, or chained from
       one) takes the attitude its own pair implies for it. This is how the first image of a
       flight / of a strip gets a heading and a tilt.
    2. The ground model is fed, for every georeferenced reference, with the height that closes the
       seam between the two poses that are actually going to be rendered.
    3. The seam error against the reference that justified the pose is measured (QA).
    `statuses` maps image name -> last published status. Mutates `corrected` and `ground`.
    Returns dict(realigned={name: new_status}, ground_pairs=[dict], seam=dict|None).
    """
    out = dict(realigned={}, ground_pairs=[], seam=None)
    if status not in GEOREFERENCED:
        return out
    C, R = np.asarray(C, dtype=float), np.asarray(R, dtype=float)
    pairs = [r for r in rels if r.b_ref is not None and r.ref in corrected and isinstance(r.geom, dict) and r.geom.get("ok")]
    for r in pairs:
        if is_georeferenced(statuses.get(r.ref)) or r.ref in out["realigned"] or r.ref not in priors:
            continue
        p, R_ref = priors[r.ref], _pair_ref_rotation(r.geom)
        if _gate(p, p.C, R_ref, cfg):
            corrected[r.ref] = Pose(p.C, R_ref, p.H, p.Gs, p.capture_time, p.src, p.gps_accuracy_m)
            out["realigned"][r.ref] = ("pair_similarity_ref" if r.geom.get("solver") == "similarity"
                                       else "pair_aligned_ref")
    for r in pairs:
        if not is_georeferenced(statuses.get(r.ref)) and r.ref not in out["realigned"]:
            continue                                     # that tile's pose is still a guess
        ref_pose = corrected[r.ref]
        closing = seam_closing_ground(ref_pose.R, ref_pose.C, R, C, r.b_ref, r.b_new)
        if closing is None or closing["n"] < cfg.min_rel_inliers:
            continue
        agl = float(C[2] - closing["ground_alt"])
        if cfg.min_agl_m <= agl <= cfg.max_agl_m:
            ground.observe(closing["ground_alt"])
            out["ground_pairs"].append(dict(ref=r.ref, ground_alt_enu=closing["ground_alt"], agl_m=agl,
                                            n=closing["n"], across_m=closing["across_m"], spread_m=closing["spread_m"]))
    if ground.known and used is not None and used.b_ref is not None and used.ref in corrected:
        ref_pose = corrected[used.ref]
        seam = seam_error(ref_pose.R, ref_pose.C, R, C, ground.value, used.b_ref, used.b_new)
        if seam["n"] > 0:                                # never publish inf/NaN: the state file is JSON
            out["seam"] = dict(ref=used.ref, median_m=seam["median"], p90_m=seam["p90"], n=seam["n"])
    return out


def update_bias(bias, prior, C, R, now=None, alpha=0.3):
    now = time.time() if now is None else now
    dC, dR = np.asarray(C) - prior.C, np.asarray(R) @ prior.R.T
    if bias is not None:
        dC = (1 - alpha) * bias.dC + alpha * dC
        # Interpolate on SO(3); averaging matrix entries would introduce shear.
        step = cv2.Rodrigues(dR @ bias.dR.T)[0]
        dR = cv2.Rodrigues(alpha * step)[0] @ bias.dR
    return Bias(dC, dR, now)
