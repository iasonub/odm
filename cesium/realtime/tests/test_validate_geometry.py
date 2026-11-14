"""Acceptance uses published poses/heights and independently recomputed pair caches."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from realtime.pair_geometry import ground_points
from realtime.pose import R_wc_from_ypr
from tools import validate_geometry as validator


class GeometryAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "output/live/fixture"
        self.work = self.root / "work/fixture"
        for directory in (self.output, self.work / "pairs", self.work / "opensfm/exif"):
            directory.mkdir(parents=True, exist_ok=True)
        self.session = dict(config={}, ground_model=dict(src="ba_chain", value=13., n_pairs=5))
        rotation = R_wc_from_ypr(90., -90., 0.)
        self.items = []
        for index, name in enumerate(validator.TARGET_IDS):
            center = np.array([42. * index, 0., 139.])
            item = dict(id=name, seq=index + 1, rev=1, status="ba_window", complete=True,
                        pose=dict(C=center.tolist(), R_wc=rotation.tolist()), ground_alt_enu=13.,
                        ground_src="ba_chain", agl_m=126., lag_s=1.,
                        png="/output/live/fixture/" + name + ".png",
                        kml="/output/live/fixture/" + name + ".kml")
            self.items.append(item)
            (self.output / (name + ".png")).write_bytes(b"existence-only fixture")
            (self.output / (name + ".kml")).write_text("<kml/>", encoding="utf-8")
            self.write_json(self.work / "opensfm/exif" / (name + ".JPG.exif"),
                            dict(camera="camera", width=2388, height=1592))
        self.write_json(self.work / "opensfm/camera_models.json",
                        {"camera": dict(projection_type="perspective", focal=40. / 36.)})
        world = np.array([[16., -10., 13.], [18., 10., 13.], [24., -10., 13.], [26., 10., 13.]])
        bearings = [(world - np.asarray(item["pose"]["C"])) @ rotation.T for item in self.items]
        projected = [ground_points(rotation, np.asarray(item["pose"]["C"]), 13., rays)[0]
                     for item, rays in zip(self.items, bearings)]
        errors = np.linalg.norm(projected[0] - projected[1], axis=1)
        self.items[1]["seam"] = dict(ref=validator.TARGET_IDS[0] + ".JPG", n=len(world),
            median_m=float(np.median(errors)), p90_m=float(np.percentile(errors, 90)),
            max_m=float(errors.max()), measurement="published_tiles")
        np.savez(self.work / "pairs" / (validator.TARGET_IDS[1] + ".npz"),
                 ref=np.array(validator.TARGET_IDS[0] + ".JPG"), b_ref=bearings[0], b_new=bearings[1])

    @staticmethod
    def write_json(path, data):
        path.write_text(json.dumps(data, allow_nan=False), encoding="utf-8")

    def validate(self):
        self.write_json(self.output / "manifest.json", dict(session="fixture", items=self.items))
        self.write_json(self.work / "session.json", self.session)
        with patch.object(validator, "ROOT", self.root):
            return validator.validate("fixture", skip_images=True)

    def test_reference_frame_is_covered_by_its_neighbors_recomputed_seam(self):
        result = self.validate()
        self.assertTrue(result["accepted"], result["checks"])
        self.assertEqual(result["ba_without_seam"], [])
        self.assertEqual(result["pair_cache"]["checked"], 1)
        self.assertEqual(result["summary"]["ba_window_seam"]["median_m"]["n"], 1)
        for source in ("argument_enu", "absolute_minus_relative"):
            self.session["ground_model"]["src"] = source
            self.assertTrue(self.validate()["checks"]["ground_source_accepted"])

    def test_backlog_lag_and_old_ground_source_fail_without_relaxed_thresholds(self):
        self.items[0]["status"] = "prior_backlog"
        self.items[0]["lag_s"] = self.items[1]["lag_s"] = 3.01
        self.session["ground_model"]["src"] = "sfm_seam"
        result = self.validate()
        for check in ("ba_window_fraction", "prior_backlog_fraction", "final_lag_median", "ground_source_accepted"):
            self.assertFalse(result["checks"][check], check)
        self.assertFalse(result["accepted"])

    def test_unmeasured_adjusted_frame_and_changed_seam_cannot_pass(self):
        extra = copy.deepcopy(self.items[0])
        extra.update(id="unmeasured", seq=3)
        self.items.append(extra)
        result = self.validate()
        self.assertEqual(result["ba_without_seam"], ["unmeasured"])
        self.assertFalse(result["checks"]["ba_frames_have_seams"])
        self.items.pop()
        self.items[1]["seam"]["median_m"] = 1.6
        result = self.validate()
        self.assertFalse(result["checks"]["ba_seam_median"])
        self.assertFalse(result["checks"]["pair_cache_recomputes_seams"])
