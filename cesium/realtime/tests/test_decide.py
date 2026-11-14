import unittest
import numpy as np
from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.pose import Pose, Rel, Bias, R_wc_from_ypr, decide, update_bias, pose_ok, is_georeferenced, settle_pair


CFG = Config()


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

    def test_missing_attitude_accepts_mount_direction_but_rejects_excessive_tilt(self):
        self.p.src = "nadir_assumed"
        for yaw in (93, 183):
            rotation = R_wc_from_ypr(yaw, -84, 0)
            rel = Rel("ref", 70, 40, "homography", np.eye(3),
                      geom={"ok": True, "solver": "homography", "R_wc_new": rotation})
            status, center, actual = self.choose(rel=[rel])
            self.assertEqual(status, "pair_aligned")
            np.testing.assert_array_equal(center, self.p.C)
            np.testing.assert_allclose(actual, rotation)
        rel.geom["R_wc_new"] = R_wc_from_ypr(93, -64, 0)
        self.assertEqual(self.choose(rel=[rel])[0], "prior")

    def test_opk_pair_still_obeys_metadata_attitude_gate(self):
        rel = Rel("ref", 70, 40, "homography", np.eye(3),
                  geom={"ok": True, "solver": "homography", "R_wc_new": R_wc_from_ypr(93, -84, 0)})
        self.assertEqual(self.choose(rel=[rel])[0], "prior")
        rel.geom["R_wc_new"] = R_wc_from_ypr(3, -84, 0)
        self.assertEqual(self.choose(rel=[rel])[0], "pair_aligned")

    def test_pair_cannot_replace_an_adjusted_reference_pose(self):
        self.assertTrue(is_georeferenced("ba_window"))
        adjusted = Pose([2., 1., 100.], R_wc_from_ypr(2, -88, 0), src="nadir_assumed")
        corrected = {"ref": adjusted}
        rel = Rel("ref", 40, 40, "5_point", np.eye(3),
                  geom=dict(ok=True, solver="two_view", R_wc_ref=R_wc_from_ypr(8, -86, 0)),
                  b_ref=np.tile([0., 0., 1.], (40, 1)), b_new=np.tile([0., 0., 1.], (40, 1)))
        ground = GroundModel()
        ground.set_estimate(12., 5)
        result = settle_pair("pair_aligned", self.p.C, self.p.R, None, [rel], corrected,
                             {"ref": self.p}, {"ref": "ba_window"}, ground, CFG)
        self.assertEqual(result["realigned"], {})
        self.assertIs(corrected["ref"], adjusted)
        self.assertEqual((ground.value, ground.src), (12., "ba_chain"))
