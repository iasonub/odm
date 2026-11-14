import unittest

import numpy as np

from realtime import pair_geometry as pg
from realtime.pose import ypr_from_R_wc, wrap180, rotation_angle
from realtime.tests.synthetic import Flight


def rot_err(Ra, Rb):
    return rotation_angle(np.asarray(Ra) @ np.asarray(Rb).T)


class PairGeometryTest(unittest.TestCase):
    def test_scale_heading_and_tilt(self):
        for seed, kw in enumerate([dict(), dict(mount_pitch=7.0, crab=-5.0), dict(mount_pitch=-6.0), dict(relief_frac=0.0, crab=4.0)]):
            fl = Flight(seed, m=2, gps_sigma=0.0, gps_sigma_z=0.0, **kw)
            b_ref, b_new = fl.match(0, 1)
            R, t = fl.relative(0, 1)
            g = pg.estimate_pair_geometry(b_ref, b_new, R, t, fl.G[0], fl.G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            self.assertEqual(g["up_src"], "ground_plane")
            self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.01)
            self.assertLess(rot_err(g["R_wc_ref"], fl.R[0]), 0.3)
            self.assertLess(rot_err(g["R_wc_new"], fl.R[1]), 0.3)
            closing = pg.seam_closing_ground(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], b_ref, b_new)
            self.assertAlmostEqual(closing["ground_alt"], fl.ground, delta=1.0)
            seam = pg.seam_error(g["R_wc_ref"], fl.G[0], g["R_wc_new"], fl.G[1], closing["ground_alt"], b_ref, b_new)
            self.assertLess(seam["median"], 0.3)

    def test_gps_noise_budget(self):
        errs = []
        for seed in range(20):
            fl = Flight(100 + seed, m=2, gps_sigma=0.3)
            b_ref, b_new = fl.match(0, 1)
            g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            errs.append(abs(g["agl_new"] / (fl.C[1][2] - fl.ground) - 1.0))
        self.assertLess(np.median(errs), 0.02)             # ~ sqrt(2) * 0.3 m / 42 m

    def test_planar_twin_is_not_used(self):
        fl = Flight(7, m=2, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
        b_ref, b_new = fl.match(0, 1)
        R_true, _ = fl.relative(0, 1)
        twins = pg.homography_candidates(b_ref, b_new)
        self.assertGreaterEqual(len(twins), 2)
        wrong = max(twins, key=lambda c: rot_err(c[0], R_true))
        self.assertGreater(rot_err(wrong[0], R_true), 5.0)
        g = pg.estimate_pair_geometry(b_ref, b_new, wrong[0], wrong[1], fl.G[0], fl.G[1])
        self.assertTrue(g["ok"], g.get("reason"))
        self.assertEqual(g["solver"], "homography")
        self.assertLess(rot_err(g["R_rel"], R_true), 0.3)
        true_t = fl.relative(0, 1)[1]
        np.testing.assert_allclose(pg.unit(g["t_rel"]), pg.unit(true_t), atol=0.01)
        self.assertAlmostEqual(g["agl_new"] / (fl.C[1][2] - fl.ground), 1.0, delta=0.02)
        g = pg.estimate_pair_geometry(b_ref, b_new, None, None, fl.G[0], fl.G[1])      # two-view solver failed
        self.assertTrue(g["ok"], g.get("reason"))

    def test_degenerate_pairs_are_rejected(self):
        fl = Flight(3, m=2, spacing=3.0)
        b_ref, b_new = fl.match(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.G[0], fl.G[1])
        self.assertFalse(g["ok"])
        self.assertEqual(g["reason"], "short_baseline")
        fl = Flight(4, m=2, spacing=8.0)                     # sqrt(2) * 0.5 / 8 > 0.08
        b_ref, b_new = fl.match(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(0, 1), fl.C[0], fl.C[1])
        self.assertEqual(g["reason"], "scale_uncertain")
        fl = Flight(5, m=2)
        b_ref, b_new = fl.match(0, 1)
        R, _ = fl.relative(0, 1)
        g = pg.estimate_pair_geometry(b_ref, b_new, R, np.array([0.0, 0.0, 1.0]), fl.G[0], fl.G[1], dict(max_rel_tilt_dev_deg=0.0))
        self.assertFalse(g["ok"])                            # nothing admissible -> caller falls back

    def test_opposite_strips_with_tilted_fixed_camera(self):
        fl = Flight(9, strips=2, m=4, mount_pitch=7.0, gps_sigma=0.0, gps_sigma_z=0.0)
        i, j = 3, 4                                          # last shot of strip a, first of strip b (same x)
        b_ref, b_new = fl.match(i, j)
        g = pg.estimate_pair_geometry(b_ref, b_new, *fl.relative(i, j), fl.G[i], fl.G[j])
        self.assertTrue(g["ok"], g.get("reason"))            # optical axes differ by ~14 deg here
        self.assertLess(rot_err(g["R_wc_new"], fl.R[j]), 0.5)

    def test_similarity_fallback_heading_in_all_quadrants(self):
        for seed in range(4):
            fl = Flight(20 + seed, m=2, crab=3.0, jitter=0.0, relief_frac=0.0, gps_sigma=0.0, gps_sigma_z=0.0)
            # rotate the whole problem about the vertical so that the track points into each quadrant
            a = np.radians(5.0 + 90.0 * seed)
            Q = np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]])   # clockwise by a
            G = fl.G @ Q.T
            R_new = fl.R[1] @ Q.T
            b_ref, b_new = fl.match(0, 1)
            g = pg.similarity_geometry(b_ref, b_new, G[0], G[1])
            self.assertTrue(g["ok"], g.get("reason"))
            self.assertLess(abs(wrap180(g["yaw_new"] - ypr_from_R_wc(R_new)[0])), 0.5)
            self.assertAlmostEqual(g["agl_ref"] / (fl.C[0][2] - fl.ground), 1.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
