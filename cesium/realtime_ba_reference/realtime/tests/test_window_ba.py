"""Plane-constrained windowed bundle adjustment: solver, tie-point store, ground height, sliding engine."""
import unittest

import numpy as np

from realtime import window_ba as wb
from realtime.tests.synthetic_ba import Flight2, F_PX, seams


def rotation_angle(R):
    return float(np.degrees(np.arccos(np.clip((np.trace(R) - 1.0) / 2.0, -1.0, 1.0))))



def fly(fl, cfg=None, engine=None, skip=(), cap=180, outliers=0.0):
    """What the live worker does per frame: register, add the inlier matches, adjust, take over the changes."""
    eng = wb.BaEngine(F_PX, cfg, engine)
    poses, grounds, results = {}, {}, []
    for j, name in enumerate(fl.names):
        if j in skip:
            continue
        eng.add_frame(name, fl.G[j], fl.start_attitude(j))
        for i in fl.neighbours(j):
            if i in skip:
                continue
            idx, x_ref, x_new = fl.match(i, j, cap, outliers)
            if len(idx) >= 30:
                eng.add_pair(fl.names[i], name, idx, x_ref, idx, x_new, chain=(i == j - 1 and fl.strip[i] == fl.strip[j]))
        res = eng.solve()
        results.append(res)
        for n, (R, C, g) in res["changed"].items():
            poses[n], grounds[n] = (R, C), g
    return eng, poses, grounds, results


class SolverTest(unittest.TestCase):
    def test_recovers_truth_from_perturbed_start(self):
        fl = Flight2(3, strips=2, m=5, px=0.0, k1=0.0, gps_xy=0.0, gps_z=0.0, relief_frac=0.0, rough=0.0)
        store = wb.TrackStore()
        for j in range(len(fl.names)):
            for i in fl.neighbours(j):
                idx, a, b = fl.match(i, j, 150)
                store.add_pair(fl.names[i], idx, a, fl.names[j], idx, b)
        cam, pt, xy = store.window(fl.names)
        rng = np.random.default_rng(0)
        R0 = np.array([wb.expm(rng.normal(0, np.radians(2.0), (1, 3)))[0] @ R for R in fl.R])
        res = wb.solve_window(R0, fl.G + rng.normal(0, 0.5, fl.G.shape), np.ones(len(fl.R), bool), fl.G, cam, pt, xy,
                              F_PX, fl.ground, dict(sigma_gps_xy=0.05, sigma_gps_z=0.05, sigma_tilt_deg=30.0, max_iterations=30))
        self.assertTrue(res["ok"], res["reason"])
        self.assertLess(max(rotation_angle(res["R"][i] @ fl.R[i].T) for i in range(len(fl.R))), 0.05)
        self.assertLess(np.abs(res["C"] - fl.C).max(), 0.05)
        self.assertLess(res["rms_px"], 0.05)

    def test_anchors_are_not_moved(self):
        fl = Flight2(4, strips=1, m=6)
        store = wb.TrackStore()
        for j in range(1, 6):
            idx, a, b = fl.match(j - 1, j, 150)
            store.add_pair(fl.names[j - 1], idx, a, fl.names[j], idx, b)
        cam, pt, xy = store.window(fl.names)
        R0 = np.array([fl.start_attitude(j) for j in range(6)])
        free = np.array([False, False, True, True, True, True])
        res = wb.solve_window(R0, fl.G.copy(), free, fl.G, cam, pt, xy, F_PX, fl.ground)
        self.assertTrue(np.array_equal(res["R"][:2], R0[:2]) and np.array_equal(res["C"][:2], fl.G[:2]))

    def test_rejections(self):
        fl = Flight2(5, strips=1, m=3)
        idx, a, b = fl.match(0, 1, 150)
        store = wb.TrackStore()
        store.add_pair("a", idx[:10], a[:10], "b", idx[:10], b[:10])
        cam, pt, xy = store.window(["a", "b"])
        R0 = np.array([fl.start_attitude(0), fl.start_attitude(1)])
        res = wb.solve_window(R0, fl.G[:2], np.ones(2, bool), fl.G[:2], cam, pt, xy, F_PX, fl.ground)
        self.assertEqual((res["ok"], res["reason"]), (False, "too_few_points"))
        store = wb.TrackStore()
        store.add_pair("a", idx, a, "b", idx, b)
        cam, pt, xy = store.window(["a", "b"])
        good = wb.solve_window(R0, fl.G[:2], np.ones(2, bool), fl.G[:2], cam, pt, xy, F_PX, fl.ground)
        bad = wb.solve_window(R0, fl.G[:2], np.ones(2, bool), fl.G[:2], cam, pt, xy, F_PX, fl.ground - 60.0)
        # One pair cannot reject a wrong height: the adjustment pushes the cameras apart (or pitches one of
        # them) until the image shift fits. That is why the height comes from the whole strip (chain_ground)
        # and is not estimated per window.
        def baseline(res):
            return float(np.linalg.norm(res["C"][1][:2] - res["C"][0][:2]))
        gps = float(np.linalg.norm(fl.G[1][:2] - fl.G[0][:2]))
        self.assertTrue(good["ok"])
        self.assertLess(abs(baseline(good) - gps), 6.0)
        self.assertGreater(baseline(bad) - baseline(good), 6.0)


class TrackStoreTest(unittest.TestCase):
    def test_tracks_merge_and_conflicts_are_dropped(self):
        store = wb.TrackStore()
        p = np.zeros((2, 2))
        store.add_pair("a", [1, 2], p, "b", [5, 6], p)
        store.add_pair("b", [5], p[:1], "c", [9], p[:1])          # a1-b5-c9 is one track of length 3
        store.add_pair("a", [2], p[:1], "c", [7], p[:1])
        store.add_pair("c", [7], p[:1], "b", [8], p[:1])          # a2-b6-c7-b8: two features of b -> mismatch
        cam, pt, xy = store.window(["a", "b", "c"])
        self.assertEqual(sorted(np.bincount(pt).tolist()), [3])
        self.assertEqual(store.connected("a"), {"b": 2, "c": 2})


class GroundTest(unittest.TestCase):
    def test_chain_is_better_than_single_pairs(self):
        rng = np.random.default_rng(1)
        agl, base = 126.0, 42.0
        pitch = np.cumsum(rng.normal(0, np.radians(1.0), 26))
        pitch -= np.linspace(pitch[0], pitch[-1], 26)             # bounded attitude, as in real flight
        pitch += rng.normal(0, np.radians(1.0), 26)
        samples = [(base, base / agl + (pitch[i + 1] - pitch[i]), 139.0) for i in range(25)]
        single = np.array([s[2] - s[0] / s[1] for s in samples])
        ground, n = wb.chain_ground(samples)
        self.assertGreater(np.abs(single - 13.0).max(), 5.0)      # one pair: 5 % per degree of pitch change
        self.assertAlmostEqual(ground, 13.0, delta=1.5)
        self.assertEqual(wb.chain_ground([]), (None, 0))

    def test_centroid_shift_ignores_common_tilt_and_distortion(self):
        for kw in (dict(mount_pitch=5.0, mount_roll=-3.0), dict(k1=-0.08), dict(yaw_offset=183.0)):
            fl = Flight2(7, strips=1, m=12, jit_roll=0.0, jit_pitch=0.0, jit_yaw=0.0, gps_xy=0.0, gps_z=0.0, **kw)
            eng = wb.BaEngine(F_PX)
            for j, name in enumerate(fl.names):
                eng.add_frame(name, fl.G[j], fl.start_attitude(j))
                if j:
                    idx, a, b = fl.match(j - 1, j)
                    eng.add_pair(fl.names[j - 1], name, idx, a, idx, b, chain=True)
            ground, n = eng.ground()
            self.assertEqual(n, 11)
            self.assertAlmostEqual(ground, fl.ground, delta=0.02 * 126)


class EngineTest(unittest.TestCase):
    def check(self, fl, along_max=0.6, across_max=0.8, tilt_max=1.2, **kw):
        eng, poses, grounds, results = fly(fl, **kw)
        along, across = seams(fl, poses, grounds)
        tilt = [np.degrees(np.arccos(np.clip(poses[n][0][2] @ fl.R[fl.names.index(n)][2], -1, 1))) for n in poses]
        self.assertLess(np.median(along), along_max)
        if len(across):
            self.assertLess(np.median(across), across_max)
        self.assertLess(np.median(tilt), tilt_max)
        self.assertAlmostEqual(np.median(list(grounds.values())), fl.ground, delta=0.04 * 126)
        return eng, poses, results

    def test_three_strips_uncalibrated_lens_tilted_mount(self):
        fl = Flight2(1, strips=3, m=10)                            # k1 = -0.04, mount 3 / -2 deg, jitter, GPS 0.5 / 1 m
        eng, poses, results = self.check(fl)
        self.assertEqual(len(poses), len(fl.names))
        self.assertEqual([r["reason"] for r in results if not r["ok"]], ["no_ground"])      # only the very first frame
        self.assertLess(max(r["rms_px"] for r in results if r["ok"]), 3.0)
        self.assertAlmostEqual(float(np.degrees(np.hypot(*eng.mount))), 3.6, delta=1.5)     # learned mount tilt

    def test_other_conditions(self):
        self.check(Flight2(2, strips=3, m=10, k1=-0.08))
        self.check(Flight2(2, strips=3, m=10, yaw_offset=183.0))                            # image-up points backwards
        self.check(Flight2(2, strips=3, m=10, gps_xy=1.5, gps_z=2.5))
        self.check(Flight2(2, strips=3, m=10, relief_frac=0.25, relief_max=15.0))
        self.check(Flight2(2, strips=3, m=10), outliers=0.05)
        self.check(Flight2(2, strips=3, m=10, jit_roll=0.3, jit_pitch=0.3, jit_yaw=0.3, k1=0.0, px=0.5,
                           mount_pitch=0.0, mount_roll=0.0), along_max=0.2, across_max=0.25, tilt_max=0.4)

    def test_long_flight_and_skipped_frames(self):
        fl = Flight2(1, strips=5, m=16)
        eng, poses, results = self.check(fl)
        self.assertGreaterEqual(sum(r["ok"] for r in results), 78)
        self.check(fl, skip=tuple(range(4, 80, 5)), across_max=1.0, tilt_max=1.5)             # backlog: every 5th frame lost

    def test_free_height_wanders_fixed_height_does_not(self):
        """Why the plane height is not adjusted: with an uncalibrated lens a free 3-D solution drifts."""
        fl = Flight2(1, strips=1, m=8)
        eng = wb.BaEngine(F_PX)
        for j, name in enumerate(fl.names):
            eng.add_frame(name, fl.G[j], fl.start_attitude(j))
            if j:
                idx, a, b = fl.match(j - 1, j)
                eng.add_pair(fl.names[j - 1], name, idx, a, idx, b, chain=True)
        ground, _ = eng.ground()
        cam, pt, xy = eng.store.window(fl.names)
        args = (np.array([fl.start_attitude(j) for j in range(8)]), fl.G.copy(), np.ones(8, bool), fl.G, cam, pt, xy, F_PX, ground)
        fixed = wb.solve_window(*args)
        free = wb.solve_window(*args, dict(sigma_ground_m=1.5, huber_ground=2.0, sigma_height_m=0.0, max_iterations=30))
        self.assertAlmostEqual(fixed["ground"], fl.ground, delta=4.0)
        self.assertGreater(abs(free["ground"] - fl.ground), 2.0 * abs(fixed["ground"] - fl.ground))

    def test_offline_calibration_of_radial_distortion(self):
        for k1 in (-0.04, 0.03, 0.0):
            fl = Flight2(1, strips=3, m=10, k1=k1)
            eng, poses, grounds, results = fly(fl)
            out = eng.calibrate()
            self.assertTrue(out["ok"], out.get("reason"))
            self.assertAlmostEqual(out["k1"], k1, delta=0.006)


if __name__ == "__main__":
    unittest.main()
