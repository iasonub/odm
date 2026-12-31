"""Harsher synthetic flights for the bundle-adjustment tests (numpy only; no OpenSfM, no image files).

Compared with synthetic.py: attitude changes from frame to frame, a tilted mount, un-modelled radial lens
distortion, clustered matches, relief, noisy GPS, and features with identities, so that tracks can be built.
"""
import numpy as np

try:                                        # inside the project: the project's own conventions
    from realtime.pose import R_wc_from_ypr, ypr_from_R_wc
except ImportError:                         # stand-alone check of the reference folder (numpy only)
    def R_wc_from_ypr(yaw_deg, pitch_deg, roll_deg):
        y, a, r = np.radians([-yaw_deg, 90.0 + pitch_deg, roll_deg])
        Rz = np.array([[np.cos(y), -np.sin(y), 0], [np.sin(y), np.cos(y), 0], [0, 0, 1]])
        Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
        Ry = np.array([[np.cos(r), 0, np.sin(r)], [0, 1, 0], [-np.sin(r), 0, np.cos(r)]])
        return (Rz @ Rx @ Ry @ np.diag([1.0, -1.0, -1.0])).T

    def ypr_from_R_wc(R_wc):
        right, down, fwd = R_wc[0], R_wc[1], R_wc[2]
        up_img, back = -down, -fwd
        return (np.degrees(np.arctan2(up_img[0], up_img[1])),
                np.degrees(np.arctan2(up_img[2], np.hypot(right[2], back[2]))) - 90.0,
                np.degrees(np.arctan2(-right[2], back[2])))

TX, TY, F_PX = 0.45, 0.30, 2653.3          # 40 mm lens on a 36 x 24 mm sensor, 2388 x 1592 px image


def bearings(x):
    h = np.column_stack([x, np.ones(len(x))])
    return h / np.linalg.norm(h, axis=1, keepdims=True)


class Flight2:
    def __init__(self, seed=0, strips=2, m=10, spacing=42.0, side=60.0, alt=139.0, ground=13.0,
                 mount_pitch=3.0, mount_roll=-2.0, yaw_offset=3.0, jit_roll=1.5, jit_pitch=1.0, jit_yaw=1.0, corr=0.5,
                 gps_xy=0.5, gps_z=1.0, px=1.0, k1=-0.04, relief_frac=0.08, relief_max=10.0, rough=0.3, density=0.035):
        rng = np.random.default_rng(seed)
        self.rng, self.ground, self.k1 = rng, ground, k1
        self.names, C, self.R, self.t, self.strip = [], [], [], [], []
        a = np.zeros(3)
        for s in range(strips):
            az = 90.0 if s % 2 == 0 else 270.0
            for i in range(m):
                x = spacing * i if s % 2 == 0 else spacing * (m - 1 - i)
                a = corr * a + np.sqrt(1 - corr ** 2) * rng.normal(0, 1, 3)        # correlated attitude changes
                self.names.append("abcdefgh"[s] + "%02d" % i)
                self.strip.append(s)
                C.append([x + rng.normal(0, 1.0), side * s + rng.normal(0, 1.0), alt + rng.normal(0, 0.7)])
                self.R.append(R_wc_from_ypr(az + yaw_offset + jit_yaw * a[0], -90 + mount_pitch + jit_pitch * a[1],
                                            mount_roll + jit_roll * a[2]))
                self.t.append(2.0 * (s * (m + 10) + i))
        self.C = np.array(C)
        self.G = self.C + np.column_stack([rng.normal(0, gps_xy, (len(C), 2)), rng.normal(0, gps_z, len(C))])
        x0, x1, y0, y1 = -120, spacing * m + 120, -120, side * (strips - 1) + 120
        n = int(density * (x1 - x0) * (y1 - y0))
        P = np.column_stack([rng.uniform(x0, x1, n), rng.uniform(y0, y1, n), ground + rng.normal(0, rough, n)])
        high = rng.random(n) < relief_frac
        P[high, 2] += rng.uniform(1.0, relief_max, high.sum())                     # trees, buildings
        self.P = P
        centres = np.column_stack([rng.uniform(x0, x1, 40 * strips), rng.uniform(y0, y1, 40 * strips)])
        d = np.linalg.norm(P[:, None, :2] - centres[None], axis=2).min(axis=1)
        self.texture = np.exp(-0.5 * (d / 18.0) ** 2) + 0.05                       # matches cluster on texture
        self.obs = []
        for i in range(len(C)):
            Xc = (P - self.C[i]) @ self.R[i].T
            x = Xc[:, :2] / Xc[:, 2:3]
            near = (Xc[:, 2] > 0) & (np.abs(x[:, 0]) < 1.5 * TX) & (np.abs(x[:, 1]) < 1.5 * TY)
            x = x * (1.0 + k1 * (x ** 2).sum(axis=1, keepdims=True))               # radial distortion, not modelled
            vis = near & (np.abs(x[:, 0]) < TX) & (np.abs(x[:, 1]) < TY)
            self.obs.append((x + rng.normal(0, px / F_PX, x.shape), vis))

    def match(self, i, j, cap=180, outliers=0.0):
        """Feature ids and normalised image points of the matches between frames i (ref) and j (new)."""
        idx = np.nonzero(self.obs[i][1] & self.obs[j][1])[0]
        if len(idx) > cap:
            idx = self.rng.choice(idx, cap, replace=False, p=self.texture[idx] / self.texture[idx].sum())
        xi, xj = self.obs[i][0][idx].copy(), self.obs[j][0][idx].copy()
        if outliers > 0 and len(idx):
            bad = self.rng.random(len(idx)) < outliers
            xj[bad] += self.rng.normal(0, 0.02, (bad.sum(), 2))
        return idx, xi, xj

    def neighbours(self, j, k_side=2):
        """Frames the live system matches frame j with: the previous one and overlapping frames of other strips."""
        out = [j - 1] if j > 0 else []
        side = [i for i in range(j) if self.strip[i] != self.strip[j] and i not in out
                and abs(self.C[i][0] - self.C[j][0]) < 30 and abs(self.C[i][1] - self.C[j][1]) < 70]
        side.sort(key=lambda i: abs(self.C[i][0] - self.C[j][0]))
        return out + side[:k_side]

    def true_bearings(self, i, idx):
        Xc = (self.P[idx] - self.C[i]) @ self.R[i].T
        x = Xc[:, :2] / Xc[:, 2:3]
        return bearings(x * (1.0 + self.k1 * (x ** 2).sum(axis=1, keepdims=True)))

    def start_attitude(self, j, error_deg=3.0):
        """What the pair-based code hands over before the adjustment: heading about right, tilt unknown (nadir)."""
        return R_wc_from_ypr(ypr_from_R_wc(self.R[j])[0] + error_deg * np.sin(1.7 * j), -90, 0)


def ground_hits(R, C, ground, b):
    d = b @ R
    return C[:2] + d[:, :2] * ((C[2] - ground) / -d[:, 2])[:, None]


def seams(fl, poses, grounds):
    """Median seam error (m) per neighbouring tile pair, tiles drawn with their own pose and ground height."""
    along, across = [], []
    for i in range(len(fl.names)):
        for j in range(i + 1, len(fl.names)):
            same = fl.strip[i] == fl.strip[j]
            if not ((same and j == i + 1) or (not same and abs(fl.C[i][0] - fl.C[j][0]) < 15)):
                continue
            a, b = fl.names[i], fl.names[j]
            if a not in poses or b not in poses:
                continue
            idx = np.nonzero(fl.obs[i][1] & fl.obs[j][1] & (np.abs(fl.P[:, 2] - fl.ground) < 1.0))[0][:250]
            if len(idx) < 30:
                continue
            g1 = ground_hits(poses[a][0], poses[a][1], grounds[a], fl.true_bearings(i, idx))
            g2 = ground_hits(poses[b][0], poses[b][1], grounds[b], fl.true_bearings(j, idx))
            (along if same else across).append(float(np.median(np.linalg.norm(g1 - g2, axis=1))))
    return np.array(along), np.array(across)
