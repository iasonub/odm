import ast
from math import cos, sin, pi
from pathlib import Path
import subprocess
import unittest

import numpy as np

from output.img2kml import im_to_ground, im_to_ground_checked
from realtime.pose import R_wc_from_ypr, ypr_from_R_wc, wrap180


def original_source():
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run(["git", "show", "11dbfb8:cesium/output/img2kml.py"], cwd=str(root),
                            capture_output=True, encoding="utf-8")
    if result.returncode:
        raise unittest.SkipTest("original snapshot unavailable")
    return result.stdout


class MathTests(unittest.TestCase):
    def test_original_body_and_1000_samples(self):
        original = next(n for n in ast.parse(original_source()).body if isinstance(n, ast.FunctionDef) and n.name == "im_to_ground")
        import inspect
        current = ast.parse(inspect.getsource(im_to_ground)).body[0]
        self.assertEqual(ast.dump(original), ast.dump(current))
        module = ast.Module(body=[original], type_ignores=[])
        namespace = dict(cos=cos, sin=sin, D2R=pi / 180)
        exec(compile(module, "original", "exec"), namespace)
        rng = np.random.default_rng(103)
        for _ in range(1000):
            args = (rng.uniform(-1000, 1000), rng.uniform(-700, 700), rng.uniform(-110, -70),
                    rng.uniform(-10, 10), rng.uniform(-180, 180), 100, 200, 80, 1400)
            np.testing.assert_allclose(im_to_ground(*args), namespace["im_to_ground"](*args), rtol=0, atol=1e-9)

    def test_ypr_roundtrip_and_ray_intersection(self):
        rng = np.random.default_rng(37)
        for _ in range(1000):
            yaw, pitch, roll = rng.uniform(-180, 180), rng.uniform(-120, -60), rng.uniform(-20, 20)
            R = R_wc_from_ypr(yaw, pitch, roll)
            result = ypr_from_R_wc(R)
            np.testing.assert_allclose([wrap180(result[0] - yaw), result[1] - pitch, wrap180(result[2] - roll)], 0, atol=1e-9)
            xp, yp, fp = rng.uniform(-800, 800), rng.uniform(-500, 500), 1400
            C = np.array([120, 230, 100])
            ray = R.T @ np.array([xp, -yp, fp])
            expected = C[:2] + ray[:2] * C[2] / -ray[2]
            actual = im_to_ground_checked(xp, yp, pitch, roll, yaw, *C, fp)
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-6)

    def test_nadir_and_invalid_rays(self):
        np.testing.assert_allclose(R_wc_from_ypr(0, -90, 0), np.diag([1, -1, -1]), atol=1e-15)
        self.assertIsNone(im_to_ground_checked(0, 0, 0, 0, 0, h_cam=100))
        self.assertIsNone(im_to_ground_checked(0, 0, -90, 0, 0, h_cam=0))
        self.assertIsNone(im_to_ground_checked(float("nan"), 0, -90, 0, 0, h_cam=100))


if __name__ == "__main__":
    unittest.main()
