import unittest
import numpy as np
from realtime.config import Config
from realtime.pose import Pose, R_wc_from_ypr, select_candidates, overlap_fraction


CFG = Config()


def pose(x, y, t):
    return Pose(np.array([x, y, 100]), R_wc_from_ypr(0, -90, 0), H=100, Gs=150, capture_time=t)


class CandidateTests(unittest.TestCase):
    def test_straight_favors_useful_baseline(self):
        poses = {str(i): pose(i * 10, 0, i) for i in range(11)}
        out = select_candidates("10", list(poses)[:-1], poses, CFG, footprint=(100, 150, 150), yaw_deg=0)
        self.assertEqual(out[:2], ["9", "7"])
        self.assertLessEqual(len(out), 5)

    def test_hover_keeps_recent_frame(self):
        poses = {str(i): pose(0, 0, i) for i in range(8)}
        # Unknown scale uses a bounded set of nearby frames, even at a hover;
        # geometry, rather than a fabricated footprint, rejects degenerate pairs.
        self.assertEqual(select_candidates("7", list(poses)[:-1], poses, CFG), ["6", "5", "4", "3", "2"])

    def test_turn_and_neighbor_strip(self):
        poses = {"old_strip": pose(0, 10, 0), "corner": pose(-30, 0, 35),
                 "previous": pose(0, 3, 39), "new": pose(0, 0, 40), "remote": pose(200, 200, 1)}
        out = select_candidates("new", ["old_strip", "remote", "corner", "previous"], poses, CFG,
                                footprint=(100, 150, 150), yaw_deg=0)
        self.assertEqual(out, ["previous", "corner", "old_strip"])

    def test_out_of_order_uses_nearest_capture_time(self):
        poses = {"early": pose(0, 0, 10), "late": pose(0, 0, 100), "new": pose(0, 0, 11)}
        self.assertEqual(select_candidates("new", ["early", "late"], poses, CFG)[0], "early")

    def test_empty(self):
        self.assertEqual(select_candidates("new", [], {"new": pose(0, 0, 0)}, CFG), [])

    def test_area_overlap_uses_image_width_and_height(self):
        self.assertAlmostEqual(overlap_fraction(np.array([60., 0.]), 0, 114, 76), 1 - 60 / 114)
        self.assertAlmostEqual(overlap_fraction(np.array([0., 42.]), 0, 114, 76), 1 - 42 / 76)
        self.assertAlmostEqual(overlap_fraction(np.array([42., 0.]), 90, 114, 76), 1 - 42 / 76)
        poses = {"side": pose(60, 0, 0), "forward": pose(0, 42, 1),
                 "diagonal": pose(60, 50, 2), "recent": pose(0, 0, 3), "new": pose(0, 0, 4)}
        out = select_candidates("new", list(poses)[:-1], poses, CFG,
                                footprint=(126, 114, 76), yaw_deg=0)
        self.assertEqual(out[0], "recent")
        self.assertIn("forward", out)
        self.assertIn("side", out)
        self.assertNotIn("diagonal", out)  # combined area overlap < 0.2

    def test_unknown_scale_ignores_stale_pose_height(self):
        poses = {"ref": pose(42, 0, 0), "recent": pose(5, 0, 1), "new": pose(0, 0, 2),
                 "remote": pose(401, 0, 0)}
        poses["new"].H = poses["new"].Gs = 0
        self.assertEqual(select_candidates("new", ["ref", "remote", "recent"], poses, CFG), ["recent", "ref"])
