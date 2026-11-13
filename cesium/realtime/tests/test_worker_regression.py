"""Additional worker checks without changing the supplied 18 reference tests."""
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from realtime import pair_geometry as pg
from realtime.tests import test_worker_flow as flow
from realtime.tests.synthetic import Flight


class WorkerRegressionTests(unittest.TestCase):
    def setUp(self):
        # Reuse fixtures, not TestCase inheritance: do not run the reference
        # suite a second time under this module.
        self.fixture = flow.WorkerFlowTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.flight = Flight(1, strips=1, m=7, mount_pitch=6., crab=3.)

    def assert_published_seams(self, state):
        checked = 0
        for name, record in state.records.items():
            seam = record.get("seam")
            if not seam:
                continue
            ref = state.records[Path(seam["ref"]).stem]
            pair_path = self.fixture.root / "work" / "t" / "pairs" / (name + ".npz")
            with np.load(pair_path, allow_pickle=False) as pair:
                self.assertEqual(pair["ref"].item(), seam["ref"])
                ground1, ok1 = pg.ground_points(np.array(ref["pose"]["R_wc"]), np.array(ref["pose"]["C"]),
                                               ref["ground_alt_enu"], pair["b_ref"])
                ground2, ok2 = pg.ground_points(np.array(record["pose"]["R_wc"]), np.array(record["pose"]["C"]),
                                               record["ground_alt_enu"], pair["b_new"])
            errors = np.linalg.norm(ground1 - ground2, axis=1)
            errors = errors[ok1 & ok2 & np.isfinite(errors)]
            self.assertEqual(seam["measurement"], "published_tiles")
            self.assertEqual(seam["ground_ref"], ref["ground_alt_enu"])
            self.assertEqual(seam["ground_new"], record["ground_alt_enu"])
            self.assertEqual(seam["n"], len(errors))
            self.assertAlmostEqual(seam["median_m"], float(np.median(errors)), delta=1e-9)
            self.assertAlmostEqual(seam["p90_m"], float(np.percentile(errors, 90)), delta=1e-9)
            self.assertAlmostEqual(seam["max_m"], float(errors.max()), delta=1e-9)
            checked += 1
        self.assertGreater(checked, 0)

    def test_reprojected_seams_use_each_png_actual_pose_and_height(self):
        state = self.fixture.run_session(self.flight.names, assumed_agl=100., flight=self.flight)
        self.assert_published_seams(state)
        for name in self.flight.names:
            revisions = [r["rev"] for r in state.history if r["id"] == name]
            self.assertEqual(revisions, sorted(set(revisions)))

    def test_restored_pair_bearings_keep_published_seams_consistent(self):
        self.fixture.run_session(self.flight.names[:2], flight=self.flight)
        state = self.fixture.run_session(self.flight.names[2:], resume=True, flight=self.flight)
        self.assert_published_seams(state)
        self.assertEqual(len(state.records), len(self.flight.names))

    def test_failed_reference_redraw_is_published_and_preserves_actual_png(self):
        original_modules = flow.stub_modules

        def modules_with_failed_redraw():
            modules = original_modules()
            write_png = modules["realtime.footprint"].write_png

            def checked_write(path, image):
                filename = Path(path).name
                if filename.startswith("a0_r") and filename != "a0_r0.png":
                    raise flow.FootprintError("synthetic redraw failure")
                return write_png(path, image)

            modules["realtime.footprint"].write_png = checked_write
            return modules

        with patch.object(flow, "stub_modules", modules_with_failed_redraw):
            state = self.fixture.run_session(self.flight.names[:3], assumed_agl=100., flight=self.flight)
        first = next(row for row in state.history if row["id"] == "a0" and row.get("png"))
        final = state.records["a0"]
        self.assertIn("重投影失败: synthetic redraw failure", final["msg"])
        self.assertEqual(final["png"], first["png"])
        self.assertEqual(final["ground_alt_enu"], first["ground_alt_enu"])
        self.assertEqual(final["pose"], first["pose"])
        self.assertGreater(final["rev"], first["rev"])
        self.assert_published_seams(state)
