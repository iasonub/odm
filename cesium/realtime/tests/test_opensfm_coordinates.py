"""Verify the installed OpenSfM coordinate/API boundary with a synthetic pair."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.osfm_session import Session
from realtime.pose import Pose, Rel, R_wc_from_ypr, rotation_angle
from realtime.tests.synthetic import Flight


class OpenSfMCoordinateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import opendm.context
            from opensfm import pygeometry, reconstruction
        except ImportError as exc:
            raise unittest.SkipTest("installed ODM runtime unavailable: " + str(exc))
        cls.pygeometry, cls.reconstruction = pygeometry, reconstruction

    def pair(self):
        flight = Flight(13, strips=1, m=3, mount_pitch=6, crab=3,
                        jitter=0, gps_sigma=0, gps_sigma_z=0, px_noise=0)
        indices = np.flatnonzero(flight.obs[0][1] & flight.obs[1][1])[:120]
        focal_ratio = 40. / 36.
        p1 = flight.obs[0][0][indices] * focal_ratio
        p2 = flight.obs[1][0][indices] * focal_ratio
        camera = self.pygeometry.Camera.create_perspective(focal_ratio, 0., 0.)
        session = Session.__new__(Session)
        session.owner, session.cfg = threading.get_ident(), Config()
        session.mount, session.ground = None, GroundModel()
        session.last_errors = []
        session.priors = {
            "ref": Pose(flight.G[0], R_wc_from_ypr(0, -90, 0), capture_time=0, src="nadir_assumed"),
            "new": Pose(flight.G[1], R_wc_from_ypr(90, -90, 0), capture_time=2, src="nadir_assumed")}
        return session, flight, camera, p1, p2

    def test_inlier_indices_use_original_normalized_image_coordinates(self):
        session, flight, camera, p1, p2 = self.pair()
        indices = np.arange(2, len(p1), 2)
        rotation, translation = flight.relative(0, 1)
        rel = Rel("ref", len(p1), len(indices), "5_point", rotation, translation)
        ri, ni = np.arange(len(p1)) * 2 + 10, np.arange(len(p1)) * 3 + 20
        with patch("realtime.osfm_session.pair_geometry.estimate_pair_geometry",
                   return_value=dict(ok=True, solver="two_view")) as geometry:
            session._georeference_pair(rel, "ref", "new", p1, p2, camera, camera, indices, ri, ni)
        expected1 = np.column_stack([p1[indices] / (40. / 36.), np.ones(len(indices))])
        expected2 = np.column_stack([p2[indices] / (40. / 36.), np.ones(len(indices))])
        expected1 /= np.linalg.norm(expected1, axis=1, keepdims=True)
        expected2 /= np.linalg.norm(expected2, axis=1, keepdims=True)
        np.testing.assert_allclose(rel.b_ref, expected1, rtol=0, atol=1e-12)
        np.testing.assert_allclose(rel.b_new, expected2, rtol=0, atol=1e-12)
        np.testing.assert_array_equal(geometry.call_args[0][0], rel.b_ref)
        np.testing.assert_array_equal(geometry.call_args[0][1], rel.b_new)
        np.testing.assert_array_equal(rel.i_ref, ri[indices])
        np.testing.assert_array_equal(rel.i_new, ni[indices])

    def test_real_two_view_output_flows_into_metric_pair_geometry(self):
        session, flight, camera, p1, p2 = self.pair()
        session.done = ["ref"]
        session.exifs = {name: {"camera": "cam"} for name in session.priors}
        session.cameras = {"cam": camera}
        points = {"ref": p1, "new": p2}
        session.data = SimpleNamespace(
            features_exist=lambda name: True,
            load_features=lambda name: SimpleNamespace(points=points[name]),
            config=dict(robust_matching_min_match=20, five_point_algo_threshold=.004,
                        five_point_refine_rec_iterations=1000, min_track_length=2))
        matches = np.column_stack([np.arange(len(p1)), np.arange(len(p1))])
        session.matching = SimpleNamespace(
            match_images_with_pairs=lambda *args: {("new", "ref"): matches},
            save_matches=lambda *args: None, clear_cache=lambda: None)
        session.reconstruction = self.reconstruction
        win, rels, timing = session.orient("new")
        self.assertIsNone(win)
        self.assertEqual(len(rels), 1, session.last_errors)
        rel = rels[0]
        self.assertGreaterEqual(rel.n_inl, Config().min_rel_inliers)
        self.assertTrue(rel.chain)
        self.assertEqual(len(rel.i_ref), len(rel.b_ref))
        self.assertEqual(len(rel.i_new), len(rel.b_new))
        self.assertTrue(rel.geom["ok"], rel.geom)
        self.assertLess(rotation_angle(rel.geom["R_wc_new"] @ flight.R[1].T), 3.)
        self.assertAlmostEqual(rel.geom["agl_new"], flight.C[1, 2] - flight.ground, delta=126. * .03)
        self.assertNotIn("window", timing)
