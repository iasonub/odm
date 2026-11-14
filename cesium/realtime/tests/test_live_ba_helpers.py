"""Persisted tracks and footprint redraw checks, independent of OpenSfM."""
import copy
import math
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

from realtime.live_mosaic import feature_stamp, footprint_shift_m, restore_tracks, save_tracks
from realtime.pose import Pose, Rel, R_wc_from_ypr
from realtime.tests.synthetic import bearings
from realtime.window_ba import BaEngine


class LiveBaHelpersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="live_ba_helpers_")
        self.root = Path(self.temp.name)
        self.path = self.root / "tracks.npz"
        self.feature_files = {name: self.root / (name + ".features") for name in ("a", "b", "c")}
        for path in self.feature_files.values():
            path.write_bytes(b"original features")
        self.sfm = types.SimpleNamespace(data=types.SimpleNamespace(
            _feature_file_legacy=lambda name: str(self.root / (name + ".missing")),
            _feature_file=lambda name: str(self.feature_files[name])))
        self.R = R_wc_from_ypr(90, -90, 0)

    def tearDown(self):
        self.temp.cleanup()

    def pair(self, ref="a", offset=0):
        x = np.column_stack([np.linspace(-0.12, 0.12, 12), np.linspace(-0.08, 0.08, 12) ** 2])
        return Rel(ref, 12, 12, "5_point", np.zeros(3),
                   b_ref=bearings(x + [0.1, 0]), b_new=bearings(x),
                   i_ref=np.arange(12) + offset, i_new=np.arange(12) + offset, chain=True)

    def engine(self):
        engine = BaEngine(2653.3)
        for i, name in enumerate(("a", "b", "c")):
            engine.add_frame(name, [20.0 * i, 0.0, 139.0], self.R)
        return engine

    def test_redraw_shift_includes_translation_rotation_and_own_ground(self):
        drawn = Pose([0, 0, 139], self.R)
        # One degree around the viewing axis still moves footprint corners.
        pose = Pose([3, 4, 142], R_wc_from_ypr(91, -90, 0))
        tile = dict(drawn=drawn, ground_used=13.0, ground=500.0)
        expected = 5.0 + max(142.0 - 15.0, 139.0 - 13.0) * math.radians(1.0) + 1.0
        self.assertAlmostEqual(footprint_shift_m(tile, pose, 15.0), expected, places=8)
        self.assertEqual(footprint_shift_m(tile, drawn, 13.0), 0.0)
        self.assertTrue(math.isinf(footprint_shift_m(dict(drawn=None), pose, 15.0)))

    def test_track_roundtrip_uses_feature_ids_without_pickle(self):
        pair = self.pair()
        stamps = {name: feature_stamp(self.sfm, name) for name in ("a", "b")}
        save_tracks(self.path, [pair], stamps)
        with np.load(self.path, allow_pickle=False) as data:
            self.assertTrue(all(data[key].dtype.kind != "O" for key in data.files))
        engine = self.engine()
        restore_tracks(self.path, "b", engine, self.sfm)
        self.assertEqual(engine.store.connected("a"), {"b": 12})
        cam, pt, xy = engine.store.window(["a", "b"])
        self.assertEqual(len(cam), 24)
        self.assertEqual(len(np.unique(pt)), 12)
        self.assertTrue(np.isfinite(xy).all())
        self.assertEqual(len(engine.samples), 1)

    def test_reextracted_features_reject_cache_without_mutating_tracks(self):
        stamps = {name: feature_stamp(self.sfm, name) for name in ("a", "b")}
        save_tracks(self.path, [self.pair()], stamps)
        self.feature_files["a"].write_bytes(b"re-extracted with new feature ordering")
        engine = self.engine()
        with self.assertRaisesRegex(ValueError, "feature file changed"):
            restore_tracks(self.path, "b", engine, self.sfm)
        self.assertEqual(engine.store.parent, {})
        self.assertEqual(engine.samples, [])

    def test_invalid_second_pair_does_not_publish_first_pair(self):
        save_tracks(self.path, [self.pair("a"), self.pair("b", 100)])
        with np.load(self.path, allow_pickle=False) as data:
            damaged = {key: data[key].copy() for key in data.files}
        damaged["1_xy_new"][0, 0] = np.nan
        np.savez_compressed(self.path, **damaged)
        engine = self.engine()
        # Existing tracks also survive; no part of the damaged archive is added.
        engine.add_pair("a", "b", [500], [[0, 0]], [500], [[0, 0]], chain=False)
        before = copy.deepcopy(engine.store.parent)
        with self.assertRaisesRegex(ValueError, "invalid track observations"):
            restore_tracks(self.path, "c", engine, self.sfm)
        self.assertEqual(engine.store.parent, before)
        self.assertEqual(engine.store.connected("c"), {})
        self.assertEqual(engine.samples, [])

    def test_atomic_track_replacement_failure_preserves_previous_archive(self):
        save_tracks(self.path, [self.pair()])
        previous = self.path.read_bytes()
        with mock.patch("realtime.live_mosaic.os.replace", side_effect=PermissionError("held file")):
            with self.assertRaises(PermissionError):
                save_tracks(self.path, [self.pair("c", 100)])
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertFalse(self.path.with_suffix(".npz.tmp").exists())

    def test_updated_attitude_preserves_an_already_adjusted_pose_and_ground(self):
        engine = self.engine()
        frame = engine.frames["a"]
        frame.update(adjusted=True, R=R_wc_from_ypr(94, -86, -2), C=np.array([1.0, 2.0, 140.0]), ground=12.5)
        saved_R, saved_C, saved_ground = frame["R"].copy(), frame["C"].copy(), frame["ground"]
        engine.set_attitude("a", R_wc_from_ypr(80, -90, 0))
        np.testing.assert_array_equal(frame["R"], saved_R)
        np.testing.assert_array_equal(frame["C"], saved_C)
        self.assertEqual(frame["ground"], saved_ground)
        self.assertTrue(frame["adjusted"])


if __name__ == "__main__":
    unittest.main()
