"""Two-view georeferencing: scale, ground height and absolute attitude of an image pair from
relative orientation plus the two GPS positions (numpy + cv2 only, no OpenSfM import).

Conventions (identical to realtime/pose.py and OpenSfM):
  * camera frame: x right, y down, z forward;  world frame: ENU (x east, y north, z up)
  * R_wc: world -> camera rotation;  C: camera centre in ENU
  * relative pose from reconstruction.two_view_reconstruction_general(p_ref, p_new, ...):
        x_new = R_rel @ x_ref + t_rel          (t_rel has arbitrary scale)
"""
import numpy as np
import cv2


def unit(v):
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    if not np.isfinite(n) or n < 1e-12:
        raise ValueError("zero-length vector")
    return v / n


def triangulate_midpoint(b_ref, b_new, R_rel, t_rel):
    """Mid-point triangulation in the REF camera frame with the baseline normalised to 1.

    Returns X (N,3), ok (N,) bool, parallax (N,) rad, O (3,) = unit vector from ref centre to new centre."""
    R_rel = np.asarray(R_rel, dtype=float)
    O = unit(-R_rel.T @ np.asarray(t_rel, dtype=float).reshape(3))
    d1 = b_ref / np.linalg.norm(b_ref, axis=1, keepdims=True)
    d2 = (b_new / np.linalg.norm(b_new, axis=1, keepdims=True)) @ R_rel      # rows = R_rel.T @ b_new_i
    e = np.einsum("ij,ij->i", d1, d2)
    den = 1.0 - e * e
    p, q = d1 @ O, d2 @ O
    with np.errstate(divide="ignore", invalid="ignore"):
        a = (p - e * q) / den
        c = (e * p - q) / den
    X = 0.5 * (a[:, None] * d1 + O + c[:, None] * d2)
    ok = (den > 1e-8) & (a > 0) & (c > 0) & np.all(np.isfinite(X), axis=1)
    return X, ok, np.arccos(np.clip(e, -1.0, 1.0)), O


def fit_plane_ransac(X, tol, iters=300, seed=0):
    """Dominant plane n.X = d0 through points X. Returns n (unit), centroid m, inlier mask."""
    rng = np.random.default_rng(seed)
    n_pts = len(X)
    best = None
    for _ in range(iters):
        i = rng.choice(n_pts, 3, replace=False)
        n = np.cross(X[i[1]] - X[i[0]], X[i[2]] - X[i[0]])
        ln = np.linalg.norm(n)
        if ln < 1e-12:
            continue
        n /= ln
        inl = np.abs((X - X[i[0]]) @ n) < tol
        if best is None or inl.sum() > best.sum():
            best = inl
    if best is None or best.sum() < 3:
        raise ValueError("plane fit failed")
    for _ in range(2):                                   # least-squares refinement on the inliers
        m = X[best].mean(axis=0)
        n = np.linalg.svd(X[best] - m)[2][2]
        best = np.abs((X - m) @ n) < tol
        if best.sum() < 3:
            raise ValueError("plane fit failed")
    m = X[best].mean(axis=0)
    n = np.linalg.svd(X[best] - m)[2][2]
    return n, m, best


def homography_candidates(b_ref, b_new, thr=0.004):
    """Plane-induced relative poses (R_rel, t_rel) from OpenCV's homography decomposition. On flat ground the
    5-point answer can be the planar 'twin' or a rotation-dominated solution; these are the alternatives."""
    x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float64)
    x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float64)
    H, mask = cv2.findHomography(x1, x2, cv2.RANSAC, thr)
    if H is None:
        return []
    _, Rs, ts, ns = cv2.decomposeHomographyMat(H, np.eye(3))
    out = []
    for R, t in zip(Rs, ts):                              # up to 4; wrong ones fail the gates downstream
        t = np.asarray(t, dtype=float).ravel()
        if np.all(np.isfinite(t)) and np.linalg.norm(t) > 1e-9:
            out.append((np.asarray(R, dtype=float), t))
    return out


def _geometry_for(b_ref, b_new, R_rel, t_rel, C_ref, C_new, down_hint, cfg, up_ref_prior=None):
    X, ok, par, O = triangulate_midpoint(b_ref, b_new, R_rel, t_rel)
    res = dict(ok=False, reason="", n_tri=int(ok.sum()), tri_ratio=float(ok.mean()) if len(ok) else 0.0)
    if ok.sum() < cfg["min_tri_points"] or ok.mean() < cfg["min_tri_ratio"]:
        res["reason"] = "cheirality"
        return res
    X, par = X[ok], par[ok]
    res["parallax_deg"] = float(np.degrees(np.median(par)))
    if res["parallax_deg"] < cfg["min_parallax_deg"]:
        res["reason"] = "low_parallax"
        return res
    depth = np.median(np.linalg.norm(X, axis=1))
    try:
        n, m, inl = fit_plane_ransac(X, cfg["plane_tol_frac"] * depth)
    except ValueError:
        res["reason"] = "plane_fit"
        return res
    if n @ m > 0:                                         # orient: n points from the ground to the camera
        n = -n
    res["plane_inlier_ratio"] = float(inl.mean())
    res["plane_tilt_deg"] = float(np.degrees(np.arccos(np.clip(-n @ down_hint, -1, 1))))

    g = np.asarray(C_new, dtype=float) - np.asarray(C_ref, dtype=float)
    B_h = float(np.hypot(g[0], g[1]))
    res["baseline_m"] = B_h
    res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / max(B_h, 1e-9))

    # --- choose the "up" direction in the ref camera frame --------------------------------------
    plane_ok = (res["plane_inlier_ratio"] >= cfg["min_plane_inlier_ratio"]
                and res["plane_tilt_deg"] <= cfg["max_plane_tilt_deg"])
    if up_ref_prior is not None:                          # real attitude metadata (OPK): trust it
        up, up_src = unit(up_ref_prior), "opk"
    elif plane_ok:
        up, up_src = n, "ground_plane"
    else:                                                 # nadir assumption: mean optical axis reversed
        up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
    b_v = float(O @ up)
    b_h = O - b_v * up
    lb = float(np.linalg.norm(b_h))
    res["baseline_horizontal_frac"] = lb
    if lb < cfg["min_baseline_horizontal_frac"]:
        res["reason"] = "baseline_not_horizontal"       # typical for the planar 'twin' solution
        return res
    s = B_h / lb                                          # metres per model unit
    if up_src == "ground_plane" and abs(s * b_v - g[2]) > max(cfg["dz_tol_m"], cfg["dz_tol_frac"] * B_h):
        # sloping ground or biased solution: do not use the plane to level the cameras
        up, up_src = unit(-(np.array([0, 0, 1.0]) + R_rel.T @ np.array([0, 0, 1.0]))), "nadir_assumed"
        b_v = float(O @ up); b_h = O - b_v * up; lb = float(np.linalg.norm(b_h))
        if lb < cfg["min_baseline_horizontal_frac"]:
            res["reason"] = "baseline_not_horizontal"
            return res
        s = B_h / lb

    # --- heights above the dominant plane, measured along 'up' ----------------------------------
    h_ref = -float(np.median(X[inl] @ up))                # ground is below the camera: up.X < 0
    h_new = h_ref + b_v
    agl_ref, agl_new = s * h_ref, s * h_new
    if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
        res["reason"] = "agl_range"
        return res

    # --- absolute attitude: world up -> up, horizontal GPS baseline -> horizontal model baseline ----
    e1 = np.array([g[0], g[1], 0.0]) / B_h
    e3 = np.array([0.0, 0.0, 1.0])
    e2 = np.cross(e3, e1)
    c1 = b_h / lb
    c3 = up
    c2 = np.cross(c3, c1)
    R_wc_ref = np.outer(c1, e1) + np.outer(c2, e2) + np.outer(c3, e3)
    R_wc_new = R_rel @ R_wc_ref
    res.update(ok=True, up_src=up_src, scale_m_per_unit=float(s), agl_ref=float(agl_ref), agl_new=float(agl_new),
               ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))),
               dz_model=float(s * b_v), dz_gps=float(g[2]),
               R_wc_ref=R_wc_ref, R_wc_new=R_wc_new,
               tilt_ref_deg=float(np.degrees(np.arccos(np.clip(-R_wc_ref[2] @ e3, -1, 1)))),
               tilt_new_deg=float(np.degrees(np.arccos(np.clip(-R_wc_new[2] @ e3, -1, 1)))))
    return res


DEFAULTS = dict(min_tri_points=20, min_tri_ratio=0.7, min_parallax_deg=2.0, plane_tol_frac=0.015,
                min_plane_inlier_ratio=0.5, max_plane_tilt_deg=35.0, min_pair_baseline_m=5.0,
                gps_rel_accuracy_m=0.5, max_pair_scale_sigma=0.08, min_baseline_horizontal_frac=0.8,
                dz_tol_m=3.0, dz_tol_frac=0.15, min_agl_m=5.0, max_agl_m=3000.0,
                max_rel_tilt_dev_deg=20.0, prefer_two_view_margin_deg=3.0, similarity_thr=0.004, min_similarity_inlier_ratio=0.5)


def estimate_pair_geometry(b_ref, b_new, R_rel, t_rel, C_ref, C_new, cfg=None, up_ref_prior=None,
                           R_rel_expected=None):
    """Scale, ground height and absolute attitude of an image pair from relative orientation + 2 GPS fixes.

    b_ref, b_new   : (N,3) bearings of the relative-orientation INLIERS (camera.pixel_bearing_many)
    R_rel, t_rel   : x_new = R_rel @ x_ref + t_rel (3x3 matrix or rotation vector, 3-vector of arbitrary scale);
                     may be None -> only the plane-induced candidates are tried
    C_ref, C_new   : GPS camera centres in the session ENU frame (metres)
    up_ref_prior   : world 'up' in the ref camera frame when real attitude metadata exists
                     (R_wc_prior_ref @ [0,0,1]); None for cameras without attitude
    R_rel_expected : expected relative rotation R_wc_prior_new @ R_wc_prior_ref.T (priors, ideally corrected by
                     the learned mount offset); None -> identity. Only its effect on the optical axis is used,
                     so a wrong prior heading does no harm, and opposite flight strips are handled.

    On a flat scene relative orientation is ambiguous (planar twin / rotation-dominated answers), so every
    candidate is evaluated and the admissible one closest to R_rel_expected wins.
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    down_hint = unit(-np.asarray(up_ref_prior, dtype=float)) if up_ref_prior is not None else np.array([0.0, 0.0, 1.0])
    R_exp = np.eye(3) if R_rel_expected is None else np.asarray(R_rel_expected, dtype=float)
    B_h = float(np.hypot(*(C_new[:2] - C_ref[:2])))
    if not np.isfinite(B_h) or B_h < cfg["min_pair_baseline_m"]:
        return dict(ok=False, reason="short_baseline", baseline_m=B_h)
    if np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h > cfg["max_pair_scale_sigma"]:
        return dict(ok=False, reason="scale_uncertain", baseline_m=B_h)
    best, reasons = None, []

    def consider(solver, Rc, tc):
        nonlocal best
        try:
            cand = _geometry_for(b_ref, b_new, Rc, tc, C_ref, C_new, down_hint, cfg, up_ref_prior)
        except ValueError as exc:
            cand = dict(ok=False, reason="degenerate:" + str(exc))
        cand["solver"] = solver
        cand["R_rel"] = Rc
        cand["t_rel"] = tc
        dR = Rc @ R_exp.T
        cand["rel_rot_dev_deg"] = float(np.degrees(np.arccos(np.clip((np.trace(dR) - 1) / 2, -1, 1))))
        # optical-axis change between the two shots, compared with the expectation
        cand["rel_tilt_dev_deg"] = float(np.degrees(np.arccos(np.clip(
            (Rc.T @ [0, 0, 1.0]) @ (R_exp.T @ [0, 0, 1.0]), -1, 1))))
        if cand["ok"] and cand["rel_tilt_dev_deg"] > cfg["max_rel_tilt_dev_deg"]:
            cand["ok"], cand["reason"] = False, "rel_tilt"
        if not cand["ok"]:
            reasons.append(solver + ":" + cand["reason"])
        elif best is None:
            best = cand
        elif best["solver"] == "two_view":                 # keep ODM's own answer unless clearly less plausible
            if cand["rel_tilt_dev_deg"] + cfg["prefer_two_view_margin_deg"] < best["rel_tilt_dev_deg"]:
                best = cand
        elif cand["rel_tilt_dev_deg"] < best["rel_tilt_dev_deg"]:
            best = cand

    if R_rel is not None and t_rel is not None:
        R0 = np.asarray(R_rel, dtype=float)
        if R0.shape != (3, 3):
            R0 = cv2.Rodrigues(R0.reshape(3))[0]
        consider("two_view", R0, np.asarray(t_rel, dtype=float).reshape(3))
    # The plane-induced alternatives are only needed when ODM's answer is missing, inadmissible or implausible.
    if best is None or best["rel_tilt_dev_deg"] > cfg["prefer_two_view_margin_deg"]:
        try:
            alternatives = homography_candidates(b_ref, b_new, cfg["similarity_thr"])
        except cv2.error:
            alternatives = []
        for R2, t2 in alternatives:
            consider("homography", R2, t2)
    if best is None:
        return dict(ok=False, reason=";".join(reasons) or "no_candidate")
    best["rejected"] = reasons
    return best


def similarity_geometry(b_ref, b_new, C_ref, C_new, cfg=None):
    """Nadir / flat-ground fallback that needs no 3-D solution.

    For two near-nadir shots the image-to-image map is a 2-D similarity  x_ref = a * Rot(phi) * x_new + p
    (x = bearing x/z, y/z; y points DOWN).  Then
        AGL_ref = B / |p|,   AGL_new = a * AGL_ref,
        yaw_ref = azimuth(GPS baseline) - atan2(p_x, -p_y),   yaw_new = yaw_ref + phi
    where yaw is the azimuth of the image-up direction (same convention as pose.ypr_from_R_wc).
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    g = C_new - C_ref
    B_h = float(np.hypot(g[0], g[1]))
    res = dict(ok=False, reason="", baseline_m=B_h, solver="similarity")
    if B_h < cfg["min_pair_baseline_m"]:
        res["reason"] = "short_baseline"
        return res
    res["scale_sigma"] = float(np.sqrt(2.0) * cfg["gps_rel_accuracy_m"] / B_h)
    if res["scale_sigma"] > cfg["max_pair_scale_sigma"]:
        res["reason"] = "scale_uncertain"
        return res
    x1 = (b_ref[:, :2] / b_ref[:, 2:3]).astype(np.float32)
    x2 = (b_new[:, :2] / b_new[:, 2:3]).astype(np.float32)
    A, inl = cv2.estimateAffinePartial2D(x2, x1, method=cv2.RANSAC, ransacReprojThreshold=cfg["similarity_thr"],
                                         maxIters=2000, confidence=0.999)
    if A is None or inl is None or int(inl.sum()) < cfg["min_tri_points"]:
        res["reason"] = "similarity_fit"
        return res
    res["inlier_ratio"] = float(inl.mean())
    if res["inlier_ratio"] < cfg["min_similarity_inlier_ratio"]:
        res["reason"] = "similarity_inliers"
        return res
    a = float(np.hypot(A[0, 0], A[1, 0]))
    phi = float(np.degrees(np.arctan2(A[1, 0], A[0, 0])))
    p = A[:, 2].astype(float)
    lp = float(np.hypot(p[0], p[1]))
    if lp < np.tan(np.radians(cfg["min_parallax_deg"])) or not (0.8 <= a <= 1.25):
        res["reason"] = "low_parallax" if lp < np.tan(np.radians(cfg["min_parallax_deg"])) else "scale_change"
        return res
    agl_ref = B_h / lp
    agl_new = a * agl_ref
    if not (cfg["min_agl_m"] <= agl_ref <= cfg["max_agl_m"] and cfg["min_agl_m"] <= agl_new <= cfg["max_agl_m"]):
        res["reason"] = "agl_range"
        return res
    yaw_ref = float(np.degrees(np.arctan2(g[0], g[1]) - np.arctan2(p[0], -p[1])))
    res.update(ok=True, up_src="nadir_assumed", agl_ref=float(agl_ref), agl_new=float(agl_new),
               yaw_ref=(yaw_ref + 180.0) % 360.0 - 180.0, yaw_new=(yaw_ref + phi + 180.0) % 360.0 - 180.0,
               ground_alt=float(0.5 * ((C_ref[2] - agl_ref) + (C_new[2] - agl_new))))
    return res


def ground_points(R_wc, C, ground_alt, bearings):
    """Intersect camera rays with the horizontal plane z = ground_alt. Returns (N,2) ENU and a validity mask."""
    d = bearings @ R_wc                                   # rows = R_wc.T @ b_i  (world directions)
    ok = d[:, 2] < -1e-6
    k = (C[2] - ground_alt) / -d[:, 2]
    return C[:2] + d[:, :2] * k[:, None], ok


def seam_error(R_ref, C_ref, R_new, C_new, ground_alt, b_ref, b_new):
    """Distance on the ground between the two projections of each matched point (metres)."""
    g1, ok1 = ground_points(R_ref, C_ref, ground_alt, b_ref)
    g2, ok2 = ground_points(R_new, C_new, ground_alt, b_new)
    ok = ok1 & ok2
    if ok.sum() == 0:
        return dict(n=0, median=float("inf"), p90=float("inf"))
    e = np.linalg.norm(g1[ok] - g2[ok], axis=1)
    return dict(n=int(ok.sum()), median=float(np.median(e)), p90=float(np.percentile(e, 90)))


def seam_closing_ground(R_ref, C_ref, R_new, C_new, b_ref, b_new):
    """Ground height (ENU U) for which the two tiles, rendered with EXACTLY these poses, agree along the
    baseline.  For every match  g_new(z) - g_ref(z) = a_k - z * c_k  is linear in the ground height z, so
    z_k = (a_k . e) / (c_k . e)  with e = unit horizontal baseline; the answer is the median over matches.
    Also returns the remaining across-track offset (metres) and the number of usable matches."""
    C_ref, C_new = np.asarray(C_ref, dtype=float), np.asarray(C_new, dtype=float)
    g = C_new[:2] - C_ref[:2]
    B = float(np.hypot(*g))
    if B < 1e-6:
        return None
    e = g / B
    d1 = b_ref @ R_ref
    d2 = b_new @ R_new
    ok = (d1[:, 2] < -1e-6) & (d2[:, 2] < -1e-6)
    D1 = d1[ok, :2] / -d1[ok, 2:3]
    D2 = d2[ok, :2] / -d2[ok, 2:3]
    a = g + C_new[2] * D2 - C_ref[2] * D1
    c = D2 - D1
    den = c @ e
    use = np.abs(den) > 1e-3
    if use.sum() < 8:
        return None
    z = float(np.median((a[use] @ e) / den[use]))
    perp = np.array([-e[1], e[0]])
    resid = a[use] - z * c[use]
    return dict(ground_alt=z, across_m=float(np.median(resid @ perp)), along_m=float(np.median(resid @ e)),
                n=int(use.sum()), spread_m=float(1.4826 * np.median(np.abs((a[use] @ e) / den[use] - z))))
