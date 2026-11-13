"""Synthetic near-nadir flights for geometry tests (numpy only; no OpenSfM, no image files)."""
import numpy as np

from realtime.pose import R_wc_from_ypr

TX, TY, F_PX = 0.45, 0.30, 2653.3          # 40 mm lens on a 36 x 24 mm sensor, 2388 x 1592 px image


def bearings(x):
    h = np.column_stack([x, np.ones(len(x))])
    return h / np.linalg.norm(h, axis=1, keepdims=True)


class Flight:
    """Strips of `m` shots flown in alternating directions over flat ground with a little relief.

    The camera is fixed to the airframe: image-up points along the heading (+crab) and the mount is
    pitched by `mount_pitch` degrees. GPS positions carry Gaussian noise; there is no attitude metadata.
    """

    def __init__(self, seed=0, strips=1, m=7, spacing=42.0, side=60.0, alt=139.0, ground=13.0, mount_pitch=0.0,
                 crab=2.0, jitter=0.3, gps_sigma=0.3, gps_sigma_z=0.4, relief_frac=0.15, px_noise=0.5):
        rng = np.random.default_rng(seed)
        self.rng, self.ground = rng, ground
        self.names, C, self.R, self.t = [], [], [], []
        for s in range(strips):
            az = 90.0 if s % 2 == 0 else 270.0
            for i in range(m):
                x = spacing * i if s % 2 == 0 else spacing * (m - 1 - i)
                self.names.append("abcdefgh"[s] + str(i))
                C.append([x, side * s, alt + rng.normal(0, 0.3)])
                self.R.append(R_wc_from_ypr(az + crab + rng.normal(0, jitter), -90 + mount_pitch + rng.normal(0, jitter),
                                            rng.normal(0, jitter)))
                self.t.append(2.0 * (s * (m + 10) + i))
        self.C = np.array(C)
        self.G = self.C + np.column_stack([rng.normal(0, gps_sigma, (len(C), 2)), rng.normal(0, gps_sigma_z, len(C))])
        n = 5000 * len(C)
        P = np.column_stack([rng.uniform(-150, spacing * m + 150, n), rng.uniform(-150, side * (strips - 1) + 150, n),
                             np.full(n, ground)])
        high = rng.random(n) < relief_frac
        P[high, 2] += rng.uniform(1.0, 8.0, high.sum())
        self.obs = []
        for i in range(len(C)):
            Xc = (P - self.C[i]) @ self.R[i].T
            x = Xc[:, :2] / Xc[:, 2:3]
            vis = (Xc[:, 2] > 0) & (np.abs(x[:, 0]) < TX) & (np.abs(x[:, 1]) < TY)
            self.obs.append((x + rng.normal(0, px_noise / F_PX, x.shape), vis))

    def match(self, i, j, cap=250):
        """Bearings of the points seen in both images (ref = i, new = j)."""
        idx = np.nonzero(self.obs[i][1] & self.obs[j][1])[0]
        if len(idx) > cap:
            idx = self.rng.choice(idx, cap, replace=False)
        return bearings(self.obs[i][0][idx]), bearings(self.obs[j][0][idx])

    def relative(self, i, j):
        """What two_view_reconstruction_general(ref=i, new=j) should return: x_new = R @ x_ref + t, |t| = 1."""
        R = self.R[j] @ self.R[i].T
        t = self.R[j] @ (self.C[i] - self.C[j])
        return R, t / np.linalg.norm(t)
