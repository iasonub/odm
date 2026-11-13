from types import SimpleNamespace
import unittest
import numpy as np
from realtime.pose import Pose, R_wc_from_ypr, select_candidates


CFG = SimpleNamespace(search_last_n=300, k_candidates=5, min_overlap=.5,
                      bh_min=.2, bh_target=.3, bh_max=.5, strip_gap_s=20)


def pose(x, y, t):
    return Pose(np.array([x, y, 100]), R_wc_from_ypr(0, -90, 0), H=100, Gs=150, capture_time=t)


class CandidateTests(unittest.TestCase):
    def test_straight_favors_useful_baseline(self):
        poses = {str(i): pose(i * 10, 0, i) for i in range(11)}
        out = select_candidates("10", list(poses)[:-1], poses, CFG)
        self.assertEqual(out[:2], ["9", "7"])
        self.assertLessEqual(len(out), 5)

    def test_hover_keeps_recent_frame(self):
        poses = {str(i): pose(0, 0, i) for i in range(8)}
        self.assertEqual(select_candidates("7", list(poses)[:-1], poses, CFG), ["6"])

    def test_turn_and_neighbor_strip(self):
        poses = {"old_strip": pose(0, 10, 0), "corner": pose(-30, 0, 35),
                 "previous": pose(0, 3, 39), "new": pose(0, 0, 40), "remote": pose(200, 200, 1)}
        out = select_candidates("new", ["old_strip", "remote", "corner", "previous"], poses, CFG)
        self.assertEqual(out, ["previous", "corner", "old_strip"])

    def test_out_of_order_uses_nearest_capture_time(self):
        poses = {"early": pose(0, 0, 10), "late": pose(0, 0, 100), "new": pose(0, 0, 11)}
        self.assertEqual(select_candidates("new", ["early", "late"], poses, CFG)[0], "early")

    def test_empty(self):
        self.assertEqual(select_candidates("new", [], {"new": pose(0, 0, 0)}, CFG), [])
