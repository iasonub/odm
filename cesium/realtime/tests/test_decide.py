from types import SimpleNamespace
import unittest
import numpy as np
from realtime.pose import Pose, Rel, Bias, R_wc_from_ypr, decide, update_bias, pose_ok


CFG = SimpleNamespace(gps_accuracy_m=3, max_dyaw_deg=20, max_tilt_deg=10,
                      min_rel_inliers=30, bias_max_age_s=30)


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.p = Pose([0, 0, 100], R_wc_from_ypr(0, -90, 0), H=100)

    def choose(self, win=None, rel=(), bias=None, corrected=None, priors=None):
        return decide(self.p, win, rel, bias, corrected or {}, CFG, priors=priors, now=100)

    def test_window_gate_and_prior(self):
        self.assertEqual(self.choose({"C": [2, 0, 100], "R_wc": self.p.R})[0], "sfm_window")
        for C, R in [([11, 0, 100], self.p.R), ([0, 0, 100], R_wc_from_ypr(21, -90, 0)),
                     ([0, 0, 100], R_wc_from_ypr(0, -70, 0)), ([float("nan"), 0, 100], self.p.R)]:
            self.assertEqual(self.choose({"C": C, "R_wc": R})[0], "prior")

    def test_relative_chain_position_and_rotation(self):
        rel = [Rel("ref", 70, 40, "5_point", np.zeros(3))]
        ref = Pose([2, 0, 100], self.p.R)
        status, C, R = self.choose(rel=rel, corrected={"ref": ref}, priors={"ref": self.p})
        self.assertEqual(status, "relative_chain")
        np.testing.assert_allclose(C, [2, 0, 100])
        self.assertEqual(self.choose(rel=rel, corrected={"ref": ref})[0], "prior")

    def test_rotation_only_and_low_inliers(self):
        rel = Rel("ref", 70, 40, "rotation_only", np.zeros(3))
        self.assertEqual(self.choose(rel=[rel], corrected={"ref": self.p})[0], "rotation_only")
        rel.n_inl = 10
        self.assertEqual(self.choose(rel=[rel], corrected={"ref": self.p})[0], "prior")

    def test_bias_age_and_gate(self):
        b = Bias(np.array([1, 0, 0]), np.eye(3), 90)
        self.assertEqual(self.choose(bias=b)[0], "prior_bias")
        b.updated_at = 69
        self.assertEqual(self.choose(bias=b)[0], "prior")
        b.updated_at, b.dC = 90, np.array([100, 0, 0])
        self.assertEqual(self.choose(bias=b)[0], "prior")

    def test_smoothed_bias_stays_rotation(self):
        b = update_bias(None, self.p, self.p.C, R_wc_from_ypr(4, -90, 0), now=90)
        b = update_bias(b, self.p, self.p.C + [1, 0, 0], R_wc_from_ypr(10, -90, 0), now=100)
        np.testing.assert_allclose(b.dR @ b.dR.T, np.eye(3), atol=1e-12)
        self.assertAlmostEqual(np.linalg.det(b.dR), 1)
        self.assertAlmostEqual(b.dC[0], .3)
        self.assertTrue(pose_ok(self.p, self.p.C + b.dC, b.dR @ self.p.R, CFG))
