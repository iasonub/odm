"""Plane-constrained windowed bundle adjustment for near-nadir frames with GPS and no attitude metadata.

numpy only: no OpenSfM, no scipy, no cv2. Conventions are those of realtime/pose.py:
  * camera frame x right, y down, z forward; world frame ENU; R_wc maps world -> camera; C is the centre
  * an observation is the normalised image point (x, y) = (b_x / b_z, b_y / b_z) of a bearing b

What is adjusted: rotation and centre of every free camera of a window, and the tie points. What is NOT
adjusted: the height of the ground plane. Cost (robust where stated):
  reprojection   || distort(proj(R_i (X_k - C_i))) - x_ik || / sigma_px        Huber
  GPS position   (C_i - G_i) / (sigma_xy, sigma_xy, sigma_z)                   loose
  ground plane   (Z_k - h) / sigma_ground                                      tight: rays meet ON the plane
  tilt           ((R_i @ down)_xy - mount_xy) / sigma_tilt                     weak, removes the null space

Why the plane is a constraint and its height comes from outside (chain_ground):
with a narrow lens, < 50 % forward overlap and flat terrain, one pair cannot tell "the second frame is
pitched" from "the ground is nearer" (both are a uniform image shift), and the perspective terms that
could tell them apart are biased by un-modelled lens distortion. A free 3-D adjustment therefore wanders
(verified in simulation and on the real replay of 2026-11-13). Along a strip the pitch differences
telescope, so the ground height follows from sum(shift) and sum(baseline) of many consecutive frames;
with that height fixed, every pair fixes the relative attitude of its two frames and the window is stable.
"""
import numpy as np

DEFAULTS = dict(
    sigma_px=1.5,              # reprojection noise, pixels of the image the focal length refers to
    huber_px=2.5,              # Huber threshold in sigmas (relief and wrong matches become outliers)
    sigma_gps_xy=1.0,          # GPS weight (metres); loose on purpose: the quality is unknown
    sigma_gps_z=2.0,
    sigma_ground_m=0.15,       # tie points are held on the plane z = h
    sigma_height_m=0.01,       # ... whose height is given, not estimated (0 = free, not recommended)
    huber_ground=1e6,
    sigma_tilt_deg=5.0,        # weak prior on the direction of "down" in the camera frame
    sigma_k1=0.0,              # > 0: also estimate radial distortion k1 (offline calibration only)
    max_iterations=10,         # every frame is re-adjusted `window` times, so a few steps per solve are enough
    min_points=30,
    min_obs_per_camera=20,
    max_rms_px=4.0,
    max_tilt_deg=25.0,
    max_gps_sigmas=12.0,       # blunder gate only; distortion-induced strain can reach several sigmas
    min_agl_m=5.0,
    max_agl_m=3000.0,
)


def skew(v):
    v = np.asarray(v, dtype=float)
    out = np.zeros(v.shape[:-1] + (3, 3))
    out[..., 0, 1], out[..., 0, 2] = -v[..., 2], v[..., 1]
    out[..., 1, 0], out[..., 1, 2] = v[..., 2], -v[..., 0]
    out[..., 2, 0], out[..., 2, 1] = -v[..., 1], v[..., 0]
    return out


def expm(w):
    """Rodrigues formula for a batch of rotation vectors (n, 3) -> (n, 3, 3)."""
    w = np.asarray(w, dtype=float)
    theta = np.linalg.norm(w, axis=-1)[..., None, None]
    K = skew(w)
    small = theta < 1e-8
    safe = np.where(small, 1.0, theta)
    a = np.where(small, 1.0 - theta ** 2 / 6.0, np.sin(safe) / safe)
    b = np.where(small, 0.5 - theta ** 2 / 24.0, (1.0 - np.cos(safe)) / safe ** 2)
    return np.eye(3) + a * K + b * (K @ K)


def huber_weight(norm, k):
    """IRLS weight of a Huber loss for residual norms already divided by sigma."""
    return np.where(norm <= k, 1.0, k / np.maximum(norm, 1e-12))


def huber_cost(norm, k):
    return np.where(norm <= k, 0.5 * norm ** 2, k * (norm - 0.5 * k))


def initial_points(R, C, cam, pt, xy, n_points, ground):
    """Start every point on the plane z = ground: mean of the ray/plane intersections of its observations."""
    rays = np.einsum("mji,mj->mi", R[cam], np.column_stack([xy, np.ones(len(xy))]))    # R.T @ (x, y, 1)
    down = np.minimum(rays[:, 2], -1e-6)
    k = (C[cam, 2] - ground) / -down
    hit = C[cam, :2] + rays[:, :2] * k[:, None]
    count = np.bincount(pt, minlength=n_points).astype(float)
    X = np.zeros((n_points, 3))
    X[:, 0] = np.bincount(pt, weights=hit[:, 0], minlength=n_points) / np.maximum(count, 1)
    X[:, 1] = np.bincount(pt, weights=hit[:, 1], minlength=n_points) / np.maximum(count, 1)
    X[:, 2] = ground
    return X


class _Problem:
    def __init__(self, R, C, free, gps, sigma_xy, sigma_z, mount, cam, pt, xy, X, ground, focal_px, cfg, k1=0.0):
        self.cfg = cfg
        self.k1, self.k1_0, self.sig_k = float(k1), float(k1), float(cfg["sigma_k1"])
        self.R, self.C = np.array(R, dtype=float), np.array(C, dtype=float)
        self.free = np.asarray(free, dtype=bool)
        self.gps = np.asarray(gps, dtype=float)
        self.sig_gps = np.column_stack([sigma_xy, sigma_xy, sigma_z]).astype(float)
        self.mount = np.broadcast_to(np.asarray(mount, dtype=float), (len(self.R), 2)).copy()
        self.cam, self.pt, self.xy = np.asarray(cam), np.asarray(pt), np.asarray(xy, dtype=float)
        self.X, self.h = np.array(X, dtype=float), float(ground)
        self.sig_n = cfg["sigma_px"] / float(focal_px)
        self.sig_g = float(cfg["sigma_ground_m"])
        self.h0, self.sig_h = float(ground), float(cfg["sigma_height_m"])
        self.sig_t = np.radians(cfg["sigma_tilt_deg"])
        self.n_cam, self.n_pt = len(self.R), len(self.X)
        self.slot = np.full(self.n_cam, -1)                 # index of a free camera in the reduced system
        self.slot[self.free] = np.arange(self.free.sum())
        self.n_free = int(self.free.sum())
        # global parameters after the cameras: plane height h, then radial distortion k1
        self.i_h = 6 * self.n_free if self.sig_g > 0 else None
        self.i_k = 6 * self.n_free + (1 if self.sig_g > 0 else 0) if self.sig_k > 0 else None
        self.dim = 6 * self.n_free + (1 if self.sig_g > 0 else 0) + (1 if self.sig_k > 0 else 0)
        # ordered pairs of observations of the same point whose cameras are both free (Schur complement)
        order = np.argsort(self.pt, kind="stable")
        counts = np.bincount(self.pt, minlength=self.n_pt)
        starts = np.concatenate([[0], np.cumsum(counts)[:-1]])
        a, b = [], []
        for m in np.unique(counts[counts > 0]):
            first = starts[counts == m]
            block = order[first[:, None] + np.arange(m)[None, :]]            # (points, m) observation indices
            a.append(np.repeat(block, m, axis=1).ravel())
            b.append(np.tile(block, (1, m)).ravel())
        a, b = (np.concatenate(a), np.concatenate(b)) if a else (np.zeros(0, int), np.zeros(0, int))
        keep = self.free[self.cam[a]] & self.free[self.cam[b]]
        self.pair_a, self.pair_b = a[keep], b[keep]

    # ------------------------------------------------------------------ residuals
    def project(self, R, C, X, k1=0.0):
        """Camera coordinates, depth, validity, undistorted and distorted normalised image points."""
        pc = np.einsum("mij,mj->mi", R[self.cam], X[self.pt] - C[self.cam])
        z = pc[:, 2]
        ok = z > 1e-6
        zs = np.where(ok, z, 1.0)
        und = pc[:, :2] / zs[:, None]
        return pc, zs, ok, und, und * (1.0 + k1 * (und ** 2).sum(axis=1, keepdims=True))

    def cost(self, R, C, X, h, k1):
        cfg = self.cfg
        _, _, ok, _, proj = self.project(R, C, X, k1)
        if self.sig_k > 0:
            extra = 0.5 * ((k1 - self.k1_0) / self.sig_k) ** 2
        else:
            extra = 0.0
        norm = np.linalg.norm(proj - self.xy, axis=1) / self.sig_n
        total = float(huber_cost(norm[ok], cfg["huber_px"]).sum()) + 1e6 * float((~ok).sum()) + extra
        f = self.free
        total += 0.5 * float((((C[f] - self.gps[f]) / self.sig_gps[f]) ** 2).sum())
        down = -R[f][:, :, 2]                                                # R @ (0, 0, -1)
        total += 0.5 * float((((down[:, :2] - self.mount[f]) / self.sig_t) ** 2).sum())
        if self.sig_g > 0:
            total += float(huber_cost(np.abs(X[:, 2] - h) / self.sig_g, cfg["huber_ground"]).sum())
            if self.sig_h > 0:
                total += 0.5 * ((h - self.h0) / self.sig_h) ** 2
        return total

    # ------------------------------------------------------------------ one damped Gauss-Newton step
    def step(self, lam):
        cfg, nf = self.cfg, self.n_free
        R, C, X, h, k1 = self.R, self.C, self.X, self.h, self.k1
        pc, z, ok, und, proj = self.project(R, C, X, k1)
        r = (proj - self.xy) / self.sig_n
        w = huber_weight(np.linalg.norm(r, axis=1), cfg["huber_px"]) * ok
        sw = np.sqrt(w)[:, None]
        r = r * sw
        r2 = (und ** 2).sum(axis=1)
        Jp = np.zeros((len(z), 2, 3))                                         # d (undistorted point) / d pc
        Jp[:, 0, 0] = Jp[:, 1, 1] = 1.0 / z
        Jp[:, 0, 2], Jp[:, 1, 2] = -und[:, 0] / z, -und[:, 1] / z
        D = (1.0 + k1 * r2)[:, None, None] * np.eye(2) + 2.0 * k1 * und[:, :, None] * und[:, None, :]
        Jp = (D @ Jp) * (sw / self.sig_n)[:, :, None]
        E = Jp @ R[self.cam]                                                  # d r / d X      (M, 2, 3)
        F = np.concatenate([-(Jp @ skew(pc)), -E], axis=2)                    # d r / d (w, C) (M, 2, 6)
        F *= self.free[self.cam][:, None, None]

        Hpp = np.zeros((self.n_pt, 3, 3))
        np.add.at(Hpp, self.pt, np.einsum("mij,mik->mjk", E, E))
        gp = np.zeros((self.n_pt, 3))
        np.add.at(gp, self.pt, np.einsum("mij,mi->mj", E, r))
        n_glob = self.dim - 6 * nf
        Hpg = np.zeros((n_glob, self.n_pt, 3))                                # point / global coupling
        Hgg, gg = np.zeros((n_glob, n_glob)), np.zeros(n_glob)
        Q = []                                                                # d r / d global, per observation
        if self.sig_g > 0:
            # (Z - h) / sigma_g:  d/dZ = 1/sigma_g,  d/dh = -1/sigma_g
            rg = (X[:, 2] - h) / self.sig_g
            wg = huber_weight(np.abs(rg), cfg["huber_ground"])
            Hpp[:, 2, 2] += wg / self.sig_g ** 2
            gp[:, 2] += wg * rg / self.sig_g
            Hpg[0, :, 2] = -wg / self.sig_g ** 2
            Hgg[0, 0] = float((wg / self.sig_g ** 2).sum())
            gg[0] = float((-wg * rg / self.sig_g).sum())
            if self.sig_h > 0:
                Hgg[0, 0] += 1.0 / self.sig_h ** 2
                gg[0] += (h - self.h0) / self.sig_h ** 2
            Q.append(None)
        if self.sig_k > 0:
            q = und * r2[:, None] * (sw / self.sig_n)                         # d r / d k1   (M, 2)
            k = n_glob - 1
            np.add.at(Hpg[k], self.pt, np.einsum("mij,mi->mj", E, q))
            Hgg[k, k] = float((q * q).sum()) + 1.0 / self.sig_k ** 2
            gg[k] = float((q * r).sum()) + (k1 - self.k1_0) / self.sig_k ** 2
            Q.append(q)
        Hpp[:, [0, 1, 2], [0, 1, 2]] *= 1.0 + lam
        Hpp[:, [0, 1, 2], [0, 1, 2]] += 1e-9
        Hinv = np.linalg.inv(Hpp)

        S = np.zeros((self.dim, self.dim))
        g = np.zeros(self.dim)
        slot = self.slot[self.cam]
        mask = slot >= 0
        W = Y = None
        if nf:
            Hcc = np.zeros((nf, 6, 6))
            np.add.at(Hcc, slot[mask], np.einsum("mij,mik->mjk", F[mask], F[mask]))
            gc = np.zeros((nf, 6))
            np.add.at(gc, slot[mask], np.einsum("mij,mi->mj", F[mask], r[mask]))
            f = self.free
            sg = self.sig_gps[f]
            Hcc[:, [3, 4, 5], [3, 4, 5]] += 1.0 / sg ** 2
            gc[:, 3:] += (C[f] - self.gps[f]) / sg ** 2
            down = -R[f][:, :, 2]
            Jt = -skew(down)[:, :2, :] / self.sig_t                           # d (down_xy) / d w
            rt = (down[:, :2] - self.mount[f]) / self.sig_t
            Hcc[:, :3, :3] += np.einsum("nij,nik->njk", Jt, Jt)
            gc[:, :3] += np.einsum("nij,ni->nj", Jt, rt)
            W = np.einsum("mij,mik->mjk", F, E)                               # (M, 6, 3)
            Y = W @ Hinv[self.pt]                                             # (M, 6, 3)
            blocks = np.zeros((nf, nf, 6, 6))
            np.add.at(blocks, (self.slot[self.cam[self.pair_a]], self.slot[self.cam[self.pair_b]]),
                      np.einsum("pij,pkj->pik", Y[self.pair_a], W[self.pair_b]))
            Scc = -blocks.transpose(0, 2, 1, 3).reshape(6 * nf, 6 * nf)
            idx = np.arange(nf)
            Scc.reshape(nf, 6, nf, 6)[idx, :, idx, :] += Hcc
            S[:6 * nf, :6 * nf] = Scc
            red = np.zeros((nf, 6))
            np.add.at(red, slot[mask], np.einsum("mij,mj->mi", Y[mask], gp[self.pt[mask]]))
            g[:6 * nf] = (gc - red).ravel()
        for a in range(n_glob):
            ia = 6 * nf + a
            for b in range(n_glob):
                S[ia, 6 * nf + b] = Hgg[a, b] - float(np.einsum("ki,kij,kj->", Hpg[a], Hinv, Hpg[b]))
            g[ia] = gg[a] - float(np.einsum("ki,kij,kj->", Hpg[a], Hinv, gp))
            if nf:
                col = np.zeros((nf, 6))
                if Q[a] is not None:
                    np.add.at(col, slot[mask], np.einsum("mji,mj->mi", F[mask], Q[a][mask]))
                np.add.at(col, slot[mask], -np.einsum("mij,mj->mi", Y[mask], Hpg[a][self.pt[mask]]))
                S[:6 * nf, ia] = S[ia, :6 * nf] = col.ravel()
        if self.sig_g > 0 and self.sig_k > 0:                                 # cross term of the two globals
            cross = -float(np.einsum("ki,kij,kj->", Hpg[0], Hinv, Hpg[1]))
            S[6 * nf, 6 * nf + 1] = S[6 * nf + 1, 6 * nf] = cross
        A = S + lam * np.diag(np.maximum(np.diag(S), 1e-12))
        try:
            delta = np.linalg.solve(A, -g)
        except np.linalg.LinAlgError:
            return None
        if not np.all(np.isfinite(delta)):
            return None
        dc = delta[:6 * nf].reshape(nf, 6)
        dg = delta[6 * nf:]
        back = gp + np.einsum("a,aki->ki", dg, Hpg) if n_glob else gp.copy()
        if nf:
            np.add.at(back, self.pt[mask], np.einsum("mji,mj->mi", W[mask], dc[slot[mask]]))
        dX = -np.einsum("kij,kj->ki", Hinv, back)
        Rn, Cn = R.copy(), C.copy()
        if nf:
            Rn[self.free] = expm(dc[:, :3]) @ R[self.free]
            Cn[self.free] = C[self.free] + dc[:, 3:]
        hn = h + (float(dg[0]) if self.sig_g > 0 else 0.0)
        kn = k1 + (float(dg[-1]) if self.sig_k > 0 else 0.0)
        return Rn, Cn, X + dX, hn, kn, S

    def run(self):
        cfg = self.cfg
        lam, cost = 1e-3, self.cost(self.R, self.C, self.X, self.h, self.k1)
        start, iterations, S = cost, 0, None
        for iterations in range(1, cfg["max_iterations"] + 1):
            trial = self.step(lam)
            if trial is None:
                lam *= 10.0
                if lam > 1e8:
                    break
                continue
            Rn, Cn, Xn, hn, kn, S = trial
            new = self.cost(Rn, Cn, Xn, hn, kn)
            if np.isfinite(new) and new < cost:
                gain = cost - new
                self.R, self.C, self.X, self.h, self.k1, cost = Rn, Cn, Xn, hn, kn, new
                lam = max(lam / 3.0, 1e-7)
                if gain < 1e-4 * max(cost, 1.0):
                    break
            else:
                lam *= 5.0
                if lam > 1e8:
                    break
        return start, cost, iterations


def solve_window(R, C, free, gps, cam, pt, xy, focal_px, ground, cfg=None, sigma_xy=None, sigma_z=None,
                 mount=(0.0, 0.0), points=None, k1=0.0):
    """Adjust the free cameras of a window.

    R (n,3,3), C (n,3)   initial world->camera rotations and centres (ENU metres) of ALL window cameras
    free (n,) bool       False = anchor: pose kept exactly (frames already adjusted and left behind)
    gps (n,3)            GPS centres; used for free cameras only
    cam, pt (M,)         camera index and point index of every observation; xy (M,2) normalised image points
    focal_px             focal length in pixels (converts sigma_px to normalised units)
    ground               initial height of the ground plane on the ENU U axis
    mount                expected (x, y) of world-down in the camera frame: (0, 0) = nadir; learned by the caller
    points               optional (K,3) initial points; default: ray/plane intersections on z = ground
    Returns a dict; when ok is False the caller keeps what it had.
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    R, C = np.asarray(R, dtype=float), np.asarray(C, dtype=float)
    free = np.asarray(free, dtype=bool)
    cam, pt, xy = np.asarray(cam, dtype=int), np.asarray(pt, dtype=int), np.asarray(xy, dtype=float)
    n = len(R)
    out = dict(ok=False, reason="", n_cameras=n, n_free=int(free.sum()), n_obs=len(cam))
    if n < 2 or not free.any():
        out["reason"] = "too_few_cameras"
        return out
    n_points = int(pt.max()) + 1 if len(pt) else 0
    out["n_points"] = n_points
    per_camera = np.bincount(cam, minlength=n)
    if n_points < cfg["min_points"] or per_camera[free].min() < cfg["min_obs_per_camera"]:
        out["reason"] = "too_few_points"
        return out
    if not (np.all(np.isfinite(R)) and np.all(np.isfinite(C)) and np.isfinite(ground)):
        out["reason"] = "bad_input"
        return out
    sigma_xy = np.full(n, cfg["sigma_gps_xy"]) if sigma_xy is None else np.asarray(sigma_xy, dtype=float)
    sigma_z = np.full(n, cfg["sigma_gps_z"]) if sigma_z is None else np.asarray(sigma_z, dtype=float)
    X = initial_points(R, C, cam, pt, xy, n_points, ground) if points is None else np.asarray(points, dtype=float)
    problem = _Problem(R, C, free, gps, sigma_xy, sigma_z, mount, cam, pt, xy, X, ground, focal_px, cfg, k1)
    start, cost, iterations = problem.run()
    R, C, X, h = problem.R, problem.C, problem.X, problem.h
    _, _, ok, _, proj = problem.project(R, C, X, problem.k1)
    err_px = np.linalg.norm(proj - xy, axis=1) * float(focal_px)
    inlier = ok & (err_px <= cfg["huber_px"] * cfg["sigma_px"])
    rms = float(np.sqrt(np.mean(err_px[inlier] ** 2))) if inlier.any() else float("inf")
    down = -R[:, :, 2]
    tilt = np.degrees(np.arccos(np.clip(down[:, 2], -1.0, 1.0)))
    shift = (C - np.asarray(gps, dtype=float)) / np.column_stack([sigma_xy, sigma_xy, sigma_z])
    agl = C[:, 2] - h
    out.update(R=R, C=C, points=X, ground=float(h), k1=float(problem.k1), cost_start=float(start), cost=float(cost),
               iterations=int(iterations), rms_px=rms, inlier_ratio=float(inlier.mean()),
               median_px=float(np.median(err_px[ok])) if ok.any() else float("inf"),
               tilt_deg=tilt, down_xy=down[:, :2].copy(), gps_shift_sigmas=np.abs(shift),
               inliers_per_camera=np.bincount(cam[inlier], minlength=n), point_inlier=inlier)
    if not (np.isfinite(cost) and np.all(np.isfinite(R)) and np.all(np.isfinite(C)) and np.isfinite(h)):
        out["reason"] = "not_finite"
    elif not ok.all() and ok.mean() < 0.9:
        out["reason"] = "points_behind_camera"
    elif rms > cfg["max_rms_px"] or inlier.mean() < 0.5:
        out["reason"] = "reprojection"
    elif out["inliers_per_camera"][free].min() < cfg["min_obs_per_camera"]:
        out["reason"] = "too_few_inliers"
    elif tilt[free].max() > cfg["max_tilt_deg"]:
        out["reason"] = "tilt"
    elif np.abs(shift[free]).max() > cfg["max_gps_sigmas"]:
        out["reason"] = "gps_shift"
    elif not (cfg["min_agl_m"] <= agl[free].min() and agl[free].max() <= cfg["max_agl_m"]):
        out["reason"] = "agl_range"
    else:
        out["ok"] = True
    return out


class TrackStore:
    """Union-find over feature observations. A track is one ground point seen in several images.

    Keys are (image, feature) with any hashable `feature`: the OpenSfM feature index in the live system.
    """

    def __init__(self):
        self.parent, self.xy, self.by_image = {}, {}, {}

    def _find(self, key):
        parent = self.parent
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != root:
            parent[key], key = root, parent[key]
        return root

    def _add(self, image, feature, xy):
        key = (image, feature)
        if key not in self.parent:
            self.parent[key] = key
            self.xy[key] = (float(xy[0]), float(xy[1]))
            self.by_image.setdefault(image, []).append(key)
        return key

    def add_pair(self, image_a, features_a, xy_a, image_b, features_b, xy_b):
        """Matched observations: features_* are index arrays, xy_* the normalised image points (N, 2)."""
        for fa, pa, fb, pb in zip(features_a, xy_a, features_b, xy_b):
            ra = self._find(self._add(image_a, fa.item() if hasattr(fa, "item") else fa, pa))
            rb = self._find(self._add(image_b, fb.item() if hasattr(fb, "item") else fb, pb))
            if ra != rb:
                self.parent[rb] = ra

    def connected(self, image):
        """Number of shared tracks with every other image: {other: count}."""
        counts = {}
        roots = {self._find(key) for key in self.by_image.get(image, ())}
        for other, keys in self.by_image.items():
            if other == image:
                continue
            shared = len({self._find(key) for key in keys} & roots)
            if shared:
                counts[other] = shared
        return counts

    def window(self, images):
        """Observations of the tracks seen by at least two of `images` (one observation per image).

        Returns cam (M,), pt (M,), xy (M, 2); cam indexes `images`. Tracks that contain two different
        features of the same image are mismatches and are dropped.
        """
        tracks = {}
        for index, image in enumerate(images):
            for key in self.by_image.get(image, ()):
                tracks.setdefault(self._find(key), []).append((index, key))
        cam, pt, xy, n = [], [], [], 0
        for members in tracks.values():
            cams = [index for index, _ in members]
            if len(cams) < 2 or len(set(cams)) != len(cams):
                continue
            for index, key in members:
                cam.append(index)
                pt.append(n)
                xy.append(self.xy[key])
            n += 1
        return np.asarray(cam, dtype=int), np.asarray(pt, dtype=int), np.asarray(xy, dtype=float).reshape(-1, 2)


def similarity_shift(xy_ref, xy_new, rounds=3):
    """Robust 2-D similarity xy_ref = a * Rot(phi) * xy_new + p between two frames.

    Returns (shift (2,), a, phi_deg, inlier ratio). `shift` is the mean displacement of the inlier matches
    (centroid to centroid), NOT the translation of the similarity: for two frames with the same tilt the
    overlap is seen symmetrically about the two principal points, so the first-order effects of tilt and
    of radial distortion cancel in the centroid shift, and |shift| * AGL = baseline.
    """
    A, B = np.asarray(xy_new, dtype=float), np.asarray(xy_ref, dtype=float)
    keep = np.ones(len(A), bool)
    p, a, phi = np.zeros(2), 1.0, 0.0
    for _ in range(rounds):
        if keep.sum() < 8:
            return None
        ma, mb = A[keep].mean(axis=0), B[keep].mean(axis=0)
        da, db = A[keep] - ma, B[keep] - mb
        c = float((da * db).sum())
        d = float((da[:, 0] * db[:, 1] - da[:, 1] * db[:, 0]).sum())
        var = float((da ** 2).sum())
        if var < 1e-12:
            return None
        a, phi = np.hypot(c, d) / var, np.arctan2(d, c)
        Rm = np.array([[np.cos(phi), -np.sin(phi)], [np.sin(phi), np.cos(phi)]])
        p = mb - a * Rm @ ma
        err = np.linalg.norm(B - (a * A @ Rm.T + p), axis=1)
        scale = 1.4826 * np.median(err[keep]) + 1e-6
        keep = err <= 3.0 * scale
    if keep.sum() < 8:
        return None
    return (B[keep] - A[keep]).mean(axis=0), float(a), float(np.degrees(phi)), float(keep.mean())


def chain_ground(samples, max_pairs=60):
    """Ground height for which the frames do not pitch systematically along the strip.

    samples: (baseline_m, shift_norm, camera_z) of consecutive frames of one strip, newest last.
    One pair gives AGL = B / shift only if both frames have the same pitch (5 % per degree at B/H = 1/3).
    Over a chain the pitch differences telescope, so  sum(shift_i - B_i / (z_i - h)) = 0  is accurate to
    (pitch range of the strip) / sum(shift): about 1 % after ten frames, 0.4 % after twenty-five.
    Returns (height, pairs used) or (None, 0).
    """
    if not len(samples):
        return None, 0
    rows = np.asarray(samples[-max_pairs:], dtype=float)
    rows = rows[np.all(np.isfinite(rows), axis=1) & (rows[:, 0] > 0) & (rows[:, 1] > 1e-4)]
    if not len(rows):
        return None, 0
    B, p, z = rows[:, 0], rows[:, 1], rows[:, 2]
    each = z - B / p
    med = np.median(each)
    mad = 1.4826 * np.median(np.abs(each - med))
    keep = np.abs(each - med) <= max(3.0 * mad, 0.15 * np.median(B / p))        # drop broken pairs
    B, p, z = B[keep], p[keep], z[keep]
    lo, hi = float(np.min(z)) - 20000.0, float(np.min(z)) - 1.0
    for _ in range(60):                                                          # monotone in h: bisection
        mid = 0.5 * (lo + hi)
        if np.sum(p - B / (z - mid)) > 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi), int(keep.sum())


ENGINE_DEFAULTS = dict(
    window=8,                  # newest frames that are re-adjusted with every new frame
    max_anchors=8,             # older, already adjusted frames that share tie points: kept fixed
    min_shared=15,             # tie points an anchor must share with the window
    k1=0.0,                    # radial distortion of the camera (tools/ba_offline.py --calibrate estimates it)
    mount_history=30,
)


class BaEngine:
    """Keeps the tie points and the adjusted poses of a session and re-adjusts a sliding window.

    Pure bookkeeping + numpy: no files, no OpenSfM, no threads. The caller feeds frames and matches in
    arrival order and renders whatever `solve` reports as changed.
    """

    def __init__(self, focal_px, cfg=None, engine=None):
        self.focal_px = float(focal_px)
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self.opt = dict(ENGINE_DEFAULTS, **(engine or {}))
        self.store = TrackStore()
        self.frames, self.order = {}, []       # name -> dict(gps, R, C, adjusted, ground, sigma)
        self.samples = []                      # (baseline, shift, camera z) of consecutive frames
        self.mounts, self.mount = [], np.zeros(2)
        self.last = None

    # ------------------------------------------------------------------ input
    def add_frame(self, name, gps, R, sigma_xy=None, sigma_z=None):
        """Register a frame with its GPS centre (ENU) and the best attitude known so far (any source)."""
        if name not in self.frames:
            self.order.append(name)
        self.frames[name] = dict(gps=np.asarray(gps, dtype=float), R=np.asarray(R, dtype=float),
                                 C=np.asarray(gps, dtype=float).copy(), adjusted=False, ground=None,
                                 sigma=(sigma_xy or self.cfg["sigma_gps_xy"], sigma_z or self.cfg["sigma_gps_z"]))

    def set_attitude(self, name, R):
        """Better starting attitude for a frame that has not been adjusted yet (e.g. from decide_ex)."""
        frame = self.frames[name]
        if not frame["adjusted"]:
            frame["R"] = np.asarray(R, dtype=float)

    def add_pair(self, ref, name, features_ref, xy_ref, features_new, xy_new, chain=False):
        """Inlier matches of one pair. chain=True for the frame nearest in capture time within one strip:
        such pairs feed the ground height (see chain_ground)."""
        xy_ref, xy_new = np.asarray(xy_ref, dtype=float), np.asarray(xy_new, dtype=float)
        self.store.add_pair(ref, features_ref, xy_ref, name, features_new, xy_new)
        if chain and ref in self.frames and name in self.frames:
            fit = similarity_shift(xy_ref, xy_new)
            a, b = self.frames[ref]["gps"], self.frames[name]["gps"]
            baseline = float(np.hypot(*(b[:2] - a[:2])))
            if fit is not None and fit[3] >= 0.5 and 0.8 <= fit[1] <= 1.25 and baseline > 1.0:
                self.samples.append((baseline, float(np.hypot(*fit[0])), float(0.5 * (a[2] + b[2]))))

    def ground(self):
        """(height, number of pairs) from the strip statistics, or (None, 0)."""
        return chain_ground(self.samples)

    # ------------------------------------------------------------------ adjustment
    def solve(self, ground=None):
        """Adjust the newest frames. `ground` overrides the chain estimate (operator value, DJI metadata).

        Returns dict(ok, reason, ground, ground_pairs, changed={name: (R, C, ground)}, rms_px, ...).
        `changed` lists every frame whose pose was (re)adjusted; nothing is touched when ok is False.
        """
        out = dict(ok=False, reason="", changed={})
        pairs = 0
        if ground is None:
            ground, pairs = self.ground()
        out.update(ground=ground, ground_pairs=pairs)
        if ground is None:
            out["reason"] = "no_ground"
            return out
        active = self.order[-self.opt["window"]:]
        shared = {}
        for name in active:
            for other, count in self.store.connected(name).items():
                if other not in active and other in self.frames and self.frames[other]["adjusted"]:
                    shared[other] = max(shared.get(other, 0), count)
        anchors = [n for n, c in sorted(shared.items(), key=lambda item: -item[1])
                   if c >= self.opt["min_shared"]][:self.opt["max_anchors"]]
        images = active + anchors
        cam, pt, xy = self.store.window(images)
        while True:       # a frame without enough tie points keeps what it has instead of blocking the window
            counts = np.bincount(cam, minlength=len(images)) if len(cam) else np.zeros(len(images), int)
            weak = [n for k, n in enumerate(images) if counts[k] < self.cfg["min_obs_per_camera"]]
            if not weak:
                break
            images = [n for n in images if n not in weak]
            active = [n for n in active if n not in weak]
            if len(images) < 2 or not active:
                out["reason"] = "too_few_points"
                return out
            cam, pt, xy = self.store.window(images)
        frames = [self.frames[n] for n in images]
        free = np.array([n in active for n in images])
        result = solve_window(np.array([f["R"] for f in frames]), np.array([f["C"] for f in frames]), free,
                              np.array([f["gps"] for f in frames]), cam, pt, xy, self.focal_px, ground, self.cfg,
                              sigma_xy=[f["sigma"][0] for f in frames], sigma_z=[f["sigma"][1] for f in frames],
                              mount=self.mount, k1=self.opt["k1"])
        self.last = result
        out.update({key: result.get(key) for key in ("reason", "rms_px", "median_px", "inlier_ratio", "iterations",
                                                     "n_points", "n_obs", "n_cameras", "n_free")})
        if not result["ok"]:
            return out
        for k, name in enumerate(images):
            if free[k]:
                frame = self.frames[name]
                frame.update(R=result["R"][k], C=result["C"][k], adjusted=True, ground=float(ground))
                out["changed"][name] = (result["R"][k], result["C"][k], float(ground))
        self.mounts.append(np.median(result["down_xy"][free], axis=0))
        self.mount = np.median(np.array(self.mounts[-self.opt["mount_history"]:]), axis=0)
        out.update(ok=True, mount=self.mount.copy(),
                   gps_shift_m=float(np.max(np.linalg.norm((result["C"] - np.array([f["gps"] for f in frames]))[free][:, :2], axis=1))))
        return out

    def calibrate(self, names=None, sigma_k1=0.1, max_iterations=60):
        """Offline: adjust `names` (default: every frame) together with the radial distortion k1.

        Only meaningful when frames flown in different directions are tied together. Returns
        dict(ok, k1, rms_px, rms_px_before); the engine itself is not modified.
        """
        images = [n for n in (names or self.order) if n in self.frames]
        ground, _ = self.ground()
        cam, pt, xy = self.store.window(images)
        if ground is None or len(images) < 2 or not len(cam):
            return dict(ok=False, reason="no_data")
        frames = [self.frames[n] for n in images]
        args = (np.array([f["R"] for f in frames]), np.array([f["C"] for f in frames]), np.ones(len(images), bool),
                np.array([f["gps"] for f in frames]), cam, pt, xy, self.focal_px, ground)
        before = solve_window(*args, dict(self.cfg, max_iterations=max_iterations), mount=self.mount, k1=self.opt["k1"])
        after = solve_window(*args, dict(self.cfg, max_iterations=max_iterations, sigma_k1=sigma_k1), mount=self.mount,
                             k1=self.opt["k1"])
        return dict(ok=bool(after["ok"]), reason=after["reason"], k1=after.get("k1"), rms_px=after.get("rms_px"),
                    rms_px_before=before.get("rms_px"), n_frames=len(images), n_obs=len(cam))
