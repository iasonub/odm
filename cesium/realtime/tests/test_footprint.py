from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import cv2
import numpy as np
from realtime.pose import R_wc_from_ypr
from realtime.footprint import FootprintError, footprint_enu, warp_to_geographic, write_png


CFG = SimpleNamespace(min_agl_m=5, min_ray_depression_deg=10, max_range_factor=6)


class FootprintTests(unittest.TestCase):
    def test_north_up_nadir_geometry(self):
        points = footprint_enu(R_wc_from_ypr(0, -90, 0), [10, 20, 120], 20, 1000, 1000, 600, CFG)
        np.testing.assert_allclose(points["ul"], [-40, 50])
        np.testing.assert_allclose(points["lr"], [60, -10])

    def test_bad_altitude_horizon_and_camera(self):
        for R, C, fp in [(R_wc_from_ypr(0, -90, 0), [0, 0, 5], 1000),
                         (R_wc_from_ypr(0, -10, 0), [0, 0, 100], 1000),
                         (R_wc_from_ypr(0, -90, 0), [0, 0, 100], 0)]:
            with self.assertRaises(FootprintError):
                footprint_enu(R, C, 0, fp, 1000, 600, CFG)

    def test_warp_preserves_colored_corners(self):
        img = np.zeros((80, 100, 3), np.uint8)
        colors = [(0, 0, 255), (0, 255, 0), (255, 0, 0), (255, 255, 0)]
        for (x, y), color in zip([(0, 0), (99, 0), (99, 79), (0, 79)], colors):
            cv2.circle(img, (x, y), 6, color, -1)
        ll = {"ul": (1, 0), "ur": (1, 1), "lr": (0, 1), "ll": (0, 0)}
        out, rect, (w, h) = warp_to_geographic(img, ll, 200)
        for (x, y), color in zip([(0, 0), (w-1, 0), (w-1, h-1), (0, h-1)], colors):
            np.testing.assert_array_equal(out[y, x, :3], color)
            self.assertEqual(out[y, x, 3], 255)
        self.assertLessEqual(max(w, h), 200)
        self.assertEqual(rect, (0, 0, 1, 1))

    def test_oblique_transparency_and_unicode_path(self):
        ll = {"ul": (1, .5), "ur": (.5, 1), "lr": (0, .5), "ll": (.5, 0)}
        out, _, _ = warp_to_geographic(np.full((100, 100, 3), 180, np.uint8), ll, 128)
        self.assertEqual(out[0, 0, 3], 0)
        self.assertEqual(out[64, 64, 3], 255)
        with tempfile.TemporaryDirectory() as d:
            path = write_png(Path(d) / "中文 空格.png", out)
            decoded = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
            np.testing.assert_array_equal(decoded, out)

    def test_dateline_and_degenerate_rejected(self):
        for ll in [{"ul": (1, -179), "ur": (1, 179), "lr": (0, 179), "ll": (0, -179)},
                   dict.fromkeys(("ul", "ur", "lr", "ll"), (0, 0))]:
            with self.assertRaises(FootprintError):
                warp_to_geographic(np.zeros((10, 10, 3), np.uint8), ll, 100)
