"""Exercise worker boundaries with a fake OpenSfM backend, no native install needed."""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

import numpy as np

from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.osfm_session import Session, extract_metadata, xmp_extensions
from realtime.pose import Pose, Rel, R_wc_from_ypr, decide, ypr_from_R_wc


class SessionFallbackTests(unittest.TestCase):
    def make_orientation_session(self):
        session = Session.__new__(Session)
        session.owner = threading.get_ident()
        session.cfg = Config()
        session.ground = GroundModel()
        session.ground.set_fixed(0., "argument_enu")
        session.mount = None
        rotation = R_wc_from_ypr(0, -90, 0)
        session.priors = {
            "new": Pose([0, 0, 100], rotation, 100, 200, 3),
            "ref": Pose([30, 0, 100], rotation, 100, 200, 1),
            "bad": Pose([40, 0, 100], rotation, 100, 200, 2),
        }
        session.done = ["ref", "bad"]
        session.exifs = {name: {"camera": "cam", "width": 2000, "height": 2000} for name in session.priors}
        session.focals = dict.fromkeys(session.priors, 1000.)
        session.cameras = {"cam": object()}
        # These cases test pair/window exception isolation. Bearings and metric
        # georeferencing are tested separately with the real camera API.
        session._georeference_pair = lambda *args: None
        session.data = SimpleNamespace(
            features_exist=lambda name: True,
            load_features=lambda name: SimpleNamespace(points=np.full((40, 2), 2 if name == "bad" else 1, dtype=float)),
            config=dict(robust_matching_min_match=20, five_point_algo_threshold=.004,
                        five_point_refine_rec_iterations=1000, min_track_length=2))
        matches = np.column_stack([np.arange(40), np.arange(40)])
        session.matching = SimpleNamespace(
            match_images_with_pairs=lambda *args: {("new", "ref"): matches, ("new", "bad"): matches},
            save_matches=lambda *args: None, clear_cache=lambda: None)
        session.tracking = SimpleNamespace(load_features=lambda *args: ({}, {}, {}, {}, {}),
            load_matches=lambda *args: [], create_tracks_manager=lambda *args: object())

        def two_view(p1, *args):
            if p1[0, 0] == 2:
                raise RuntimeError("synthetic pair failure")
            return np.zeros(3), np.array([1., 0., 0.]), list(range(40)), {"method": "5_point"}

        def incremental(*args):
            raise RuntimeError("synthetic bundle failure")

        session.reconstruction = SimpleNamespace(two_view_reconstruction_general=two_view,
                                                incremental_reconstruction=incremental)
        return session

    def test_pair_and_window_errors_preserve_relative_fallback(self):
        session = self.make_orientation_session()
        with self.assertLogs("realtime.osfm_session", level="WARNING"):
            win, rels, timing = session.orient("new")
        self.assertIsNone(win)
        self.assertEqual([r.ref for r in rels], ["ref"])
        self.assertEqual(len(session.last_errors), 2)
        self.assertIn("window", timing)
        self.assertIn("new", session.done)
        status, C, R = decide(session.priors["new"], win, rels, None, session.priors,
                              session.cfg, priors=session.priors)
        self.assertEqual(status, "relative_chain")
        np.testing.assert_allclose(C, session.priors["new"].C)

    def test_window_without_new_image_keeps_relative_solution(self):
        session = self.make_orientation_session()
        session.reconstruction.incremental_reconstruction = lambda *args: ({}, [SimpleNamespace(shots={"a": None, "b": None})])
        with self.assertLogs("realtime.osfm_session", level="WARNING"):
            win, rels, timing = session.orient("new")
        self.assertIsNone(win)
        self.assertEqual(len(rels), 1)
        self.assertEqual(len(session.last_errors), 1)

    def test_legacy_tracking_api_receives_six_arguments(self):
        session = self.make_orientation_session()
        session.tracking.load_features = lambda *args: ({}, {}, {}, {})
        called = []

        def create_tracks(features, colors, segmentations, instances, matches, min_length):
            called.append(min_length)
            return object()

        session.tracking.create_tracks_manager = create_tracks
        with self.assertLogs("realtime.osfm_session", level="WARNING"):
            _, rels, _ = session.orient("new")
        self.assertEqual(called, [2])
        self.assertEqual(len(rels), 1)

    def test_feature_ids_follow_inliers_and_homography_replaces_translation(self):
        session = self.make_orientation_session()
        session.last_errors = []
        p1 = np.arange(80, dtype=float).reshape(40, 2) / 100.
        p2 = p1 + [.1, .2]
        camera = SimpleNamespace(pixel_bearing_many=lambda points: np.column_stack([points, np.ones(len(points))]))
        ri, ni, index = np.arange(40) * 2 + 11, np.arange(40) * 3 + 20, np.arange(10, 40)
        selected_R, selected_t = np.eye(3), np.array([.2, 1., .3])
        rel = Rel("ref", 40, len(index), "5_point", np.zeros(3), np.array([1., 0., 0.]))
        with patch("realtime.osfm_session.pair_geometry.estimate_pair_geometry",
                   return_value=dict(ok=True, solver="homography", R_rel=selected_R, t_rel=selected_t)):
            Session._georeference_pair(session, rel, "ref", "new", p1, p2, camera, camera, index, ri, ni)
        np.testing.assert_array_equal(rel.i_ref, ri[index])
        np.testing.assert_array_equal(rel.i_new, ni[index])
        np.testing.assert_allclose(rel.b_ref[:, :2], p1[index])
        np.testing.assert_allclose(rel.b_new[:, :2], p2[index])
        np.testing.assert_array_equal(rel.R, selected_R)
        np.testing.assert_array_equal(rel.t, selected_t)
        self.assertEqual(rel.method, "homography")

    def test_failed_two_view_has_no_track_ids_even_if_homography_recovers(self):
        session = self.make_orientation_session()
        session.last_errors = []
        points = np.zeros((40, 2))
        camera = SimpleNamespace(pixel_bearing_many=lambda p: np.column_stack([p, np.ones(len(p))]))
        for rotation, inliers in ((None, np.arange(40)), (np.zeros(3), np.arange(10))):
            rel = Rel("ref", 40, len(inliers), "failed", rotation)
            with patch("realtime.osfm_session.pair_geometry.estimate_pair_geometry",
                       return_value=dict(ok=True, solver="homography", R_rel=np.eye(3), t_rel=np.ones(3))):
                Session._georeference_pair(session, rel, "ref", "new", points, points, camera, camera,
                                           inliers, np.arange(40), np.arange(40))
            self.assertIsNone(rel.i_ref)
            self.assertIsNone(rel.i_new)
            self.assertEqual(len(rel.b_ref), 40)

    def test_chain_marks_only_nearest_capture_time_within_strip_gap(self):
        session = self.make_orientation_session()
        session.reconstruction.two_view_reconstruction_general = lambda *args: (
            np.zeros(3), np.array([1., 0., 0.]), list(range(40)), {"method": "5_point"})
        _, rels, _ = session.orient("new", max_candidates=2)
        self.assertEqual({r.ref: r.chain for r in rels}, {"ref": False, "bad": True})
        session.priors["new"].capture_time = 100.
        _, rels, _ = session.orient("new", max_candidates=2)
        self.assertFalse(any(r.chain for r in rels))

    def test_ba_engines_are_separate_by_camera_and_use_configured_limits(self):
        session = self.make_orientation_session()
        session.cfg = Config(ba_sigma_px=2., ba_k1=-.03, ba_window=6)
        first = session.ba_engine(1000., camera="cam")
        self.assertIs(session.ba_engine(1000.), first)
        self.assertIs(session.ba_engine(1000., camera="cam"), first)
        second = session.ba_engine(1000., camera="other")
        self.assertIsNot(first, second)
        self.assertIsNot(first, session.ba_engine(2000., camera="cam"))
        self.assertEqual((first.cfg["sigma_px"], first.opt["k1"], first.opt["window"]), (2., -.03, 6))
        self.assertEqual(first.cfg["max_rms_px"], session.cfg.ba_max_rms_px)
        session.exifs["bad"]["camera"] = "other"
        with self.assertRaisesRegex(ValueError, "camera"):
            session.ba_engine(1000.)
        for focal in (0., -1., float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                session.ba_engine(focal, camera="cam")

    def ingest_without_opk(self, directory, previous_time, previous_x, shot_time=10, stds=None):
        session = Session.__new__(Session)
        session.owner, session.cfg = threading.get_ident(), Config()
        session.directory = Path(directory)
        path = session.directory / "new.JPG"
        path.write_bytes(b"fake")
        metadata = dict(gps=dict(latitude=20., longitude=10., altitude=100., **(stds or {})),
                        width=1000, height=800, camera="cam", capture_time=10)
        camera = SimpleNamespace(projection_type="perspective",
            get_K_in_pixel_coordinates=lambda *args: np.diag([1000., 1000., 1.]))
        session.data = SimpleNamespace(load_image_list=lambda: None,
            save_exif=lambda *args: None, camera_models_exist=lambda: True,
            load_camera_models=lambda: {"cam": camera})
        session.exif = SimpleNamespace(extract_exif_from_file=lambda *args, **kwargs: metadata,
                                     camera_id=lambda d: "cam")
        session.reference = SimpleNamespace(to_topocentric=lambda lat, lon, alt: (lon, lat, alt))
        session.ground = GroundModel()
        session.ground.set_fixed(0., "argument_enu")
        session._ground_argument = None
        session.focals, session.track_yaw_ok = {}, {}
        session.priors = {"previous": Pose([previous_x, 20, 100], R_wc_from_ypr(90, -90, 0), capture_time=previous_time)}
        session.exifs = {}
        return session.ingest(path, shot_time)[2]

    def test_missing_opk_heading_is_forward_for_out_of_order_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            early = self.ingest_without_opk(directory, previous_time=20, previous_x=20)
            late = self.ingest_without_opk(directory, previous_time=5, previous_x=5)
            self.assertAlmostEqual(ypr_from_R_wc(early.R)[0], 90.)
            self.assertAlmostEqual(ypr_from_R_wc(late.R)[0], 90.)
            self.assertEqual(early.src, "nadir_assumed")

    def test_metadata_capture_time_used_when_watcher_time_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            prior = self.ingest_without_opk(directory, previous_time=5, previous_x=5, shot_time=0)
            self.assertAlmostEqual(ypr_from_R_wc(prior.R)[0], 90.)
            self.assertEqual(prior.capture_time, 10)

    def test_rtk_standard_deviations_set_conservative_pose_accuracy(self):
        with tempfile.TemporaryDirectory() as directory:
            prior = self.ingest_without_opk(directory, 5, 5,
                stds={"latitude_std": .02, "longitude_std": .03, "altitude_std": .08,
                      "invalid_std": "bad", "zero_std": 0, "nan_std": float("nan")})
            self.assertAlmostEqual(prior.gps_accuracy_m, .08)
            fallback = self.ingest_without_opk(directory, 5, 5)
            self.assertEqual(fallback.gps_accuracy_m, 3.)


class MetadataCompatibilityTests(unittest.TestCase):
    def test_exif_signature_adapts_both_generations(self):
        def old(stream, loader, use_size, name=None):
            return {"name": name, "size": loader()}

        def new(stream, loader, use_size, default_projection_type, name=None):
            return {"name": name, "projection": default_projection_type}

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "img.JPG"
            path.write_bytes(b"fake")
            self.assertEqual(extract_metadata(SimpleNamespace(extract_exif_from_file=old), path,
                                              lambda: (10, 20), "img"), {"name": "img", "size": (10, 20)})
            self.assertEqual(extract_metadata(SimpleNamespace(extract_exif_from_file=new), path,
                                              lambda: (10, 20), "img")["projection"], "perspective")

    def test_shareuav_empty_altitude_ref_normalized_only_for_zero(self):
        def failing_extract(stream, loader, use_size, name=None):
            raise IndexError("string index out of range")

        instances = []

        class FakeEXIF:
            def __init__(self, stream, loader, use_size, name=None):
                self.tags = {"GPS GPSAltitudeRef": SimpleNamespace(values="")}
                instances.append(self)

            def extract_exif(self):
                return {"gps": {"altitude": 123. if self.tags["GPS GPSAltitudeRef"].values == [0] else None}}

        module = SimpleNamespace(extract_exif_from_file=failing_extract, EXIF=FakeEXIF)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "img.JPG"
            path.write_bytes(b"fake")
            image = MagicMock()
            image.__enter__.return_value = image
            image.getexif.return_value.get_ifd.return_value = {5: "\x00"}
            with patch("PIL.Image.open", return_value=image):
                result = extract_metadata(module, path, lambda: (10, 20), "img")
            self.assertEqual(result["gps"]["altitude"], 123.)
            self.assertEqual(result["metadata_extensions"]["GPSAltitudeRef"], "normalized_ascii_nul")
            self.assertEqual(len(instances), 1)
            # A below-sea-level tag (1) is never silently converted to zero.
            image.getexif.return_value.get_ifd.return_value = {5: 1}
            with patch("PIL.Image.open", return_value=image), self.assertRaises(IndexError):
                extract_metadata(module, path, lambda: (10, 20), "img")
            self.assertEqual(len(instances), 1)

    def test_dji_xmp_extensions_scan_all_app1_segments(self):
        def segment(marker, payload):
            return b"\xff" + marker + (len(payload) + 2).to_bytes(2, "big") + payload

        xml = b'''<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:d="http://www.dji.com/drone-dji/1.0/">
<rdf:RDF><rdf:Description d:RelativeAltitude="+76.500" d:RtkStdLat="0.01" d:RtkStdLon="0.02"><d:RtkStdHgt>0.04</d:RtkStdHgt></rdf:Description></rdf:RDF></x:xmpmeta>'''
        # Deliberately put XMP after 1 MB: metadata location is not a prefix assumption.
        jpg = b"\xff\xd8" + segment(b"\xe2", b"x" * 60000) * 20
        jpg += segment(b"\xe1", b"http://ns.adobe.com/xap/1.0/\x00" + xml) + b"\xff\xd9"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "img.JPG"
            path.write_bytes(jpg)
            self.assertEqual(xmp_extensions(path), dict(relative_altitude=76.5, latitude_std=.01,
                                                       longitude_std=.02, altitude_std=.04))
            path.write_bytes(b"\xff\xd8\xff\xe1\x00\x30bad")
            self.assertEqual(xmp_extensions(path), {})


if __name__ == "__main__":
    unittest.main()
