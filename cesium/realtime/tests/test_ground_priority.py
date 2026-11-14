"""Measured height sources must replace provisional estimates, never fixed values."""
from types import SimpleNamespace
import unittest

import numpy as np

from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.osfm_session import Session


class GroundPriorityTests(unittest.TestCase):
    def session(self, argument=None, assumed=0):
        session = Session.__new__(Session)
        session.cfg = Config(assumed_agl_m=assumed)
        session.ground = GroundModel()
        session._ground_argument = argument
        # Deliberately use a nonzero reference altitude: CLI/EXIF values are
        # geographic heights and must be converted once to the ENU plane.
        session.reference = SimpleNamespace(lat=33., lon=120.,
            to_topocentric=lambda lat, lon, alt: (0., 0., alt - 100.))
        return session

    def init(self, session, relative=None):
        session._init_ground(dict(latitude=33., longitude=120., altitude=139.),
                             relative, np.array([0., 0., 39.]))

    def test_no_metadata_keeps_scale_unknown(self):
        session = self.session()
        self.init(session)
        self.assertFalse(session.ground.known)
        for invalid in (float("nan"), float("inf"), -1., 0.):
            self.init(session, invalid)
            self.assertFalse(session.ground.known)

    def test_relative_height_replaces_assumed_and_image_estimates(self):
        for source in ("assumed_agl", "sfm_seam", "ba_chain"):
            with self.subTest(source=source):
                session = self.session(assumed=100)
                if source == "assumed_agl":
                    self.init(session)
                    self.assertEqual(session.ground.value, -61.)
                elif source == "sfm_seam":
                    session.ground.observe(-80.)
                else:
                    session.ground.set_estimate(-80., 10)
                self.assertEqual(session.ground.src, source)
                self.init(session, 126.)
                self.assertEqual(session.ground.src, "absolute_minus_relative")
                self.assertEqual(session.ground.value, -87.)
                session.ground.observe(-70.)
                self.init(session, 110.)
                self.assertEqual(session.ground.value, -87.)
                self.assertGreater(len(session.ground.samples), 0)

    def test_explicit_ground_wins_and_is_converted_once(self):
        session = self.session(argument=12.)
        self.init(session, 126.)
        self.assertEqual(session.ground.src, "argument_enu")
        self.assertEqual(session.ground.value, -88.)
        for _ in range(2):
            self.init(session, 110.)
            session.ground.observe(-70.)
            self.assertEqual(session.ground.value, -88.)

    def test_dji_ground_remains_fixed_while_collecting_pair_estimates(self):
        session = self.session()
        self.init(session, 126.)
        for value in (-80., -81., -82., -83., -84.):
            session.ground.observe(value)
        self.assertEqual(session.ground.value, -87.)
        self.assertTrue(session.ground.reliable)
        self.assertEqual(len(session.ground.samples), 5)
        self.assertGreater(session.ground.spread(), 0.)

    def test_ba_chain_requires_enough_pairs_and_survives_round_trip(self):
        ground = GroundModel(stable_pairs=5)
        for value in (10., 10., 10., 10., 10., 10.):
            ground.observe(value)
        self.assertFalse(ground.reliable)  # pair count alone no longer certifies a height
        ground.set_estimate(12., 4)
        self.assertFalse(ground.reliable)
        ground.set_estimate(13., 5)
        self.assertTrue(ground.reliable)
        restored = GroundModel.from_json(ground.to_json(), stable_pairs=5)
        self.assertEqual((restored.value, restored.src, restored.n_pairs), (13., "ba_chain", 5))
        self.assertTrue(restored.reliable)
        restored.observe(-40.)
        self.assertEqual((restored.value, restored.src), (13., "ba_chain"))

    def test_fixed_height_wins_over_ba_chain_and_invalid_estimate_is_ignored(self):
        for source in GroundModel.FIXED:
            ground = GroundModel()
            ground.set_fixed(12., source)
            ground.set_estimate(20., 60)
            self.assertEqual((ground.value, ground.src), (12., source))
        ground = GroundModel()
        ground.set_estimate(12., 5)
        for invalid in (None, float("nan"), float("inf")):
            ground.set_estimate(invalid, 6)
            self.assertEqual((ground.value, ground.n_pairs), (12., 5))
