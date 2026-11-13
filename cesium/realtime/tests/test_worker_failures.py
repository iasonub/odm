"""Cheap fault-injection coverage: known poses replace expensive geometry solvers."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from realtime.live_mosaic import save_pair_bearings
from realtime.pose import Rel, R_wc_from_ypr
from realtime.tests import test_worker_flow as flow


def known_orientation(session, name, **kwargs):
    """Supply an exact horizontal pair; exercise the real worker bookkeeping."""
    flow.FakeSession.features.add(name)
    session.last_errors = []
    rels = []
    if session.done:
        ref = session.done[-1]
        rotation = R_wc_from_ypr(90., -90., 0.)
        x, y = np.meshgrid(np.linspace(-20., 70., 10), np.linspace(-25., 25., 4))
        points = np.column_stack([x.ravel() + session.priors[ref].C[0], y.ravel(), np.full(x.size, 13.)])

        def bearings(center):
            rays = (points - center) @ rotation.T
            return rays / np.linalg.norm(rays, axis=1, keepdims=True)

        rels.append(Rel(ref, len(points), len(points), "5_point", np.zeros(3),
                        geom=dict(ok=True, solver="two_view", R_wc_ref=rotation, R_wc_new=rotation),
                        b_ref=bearings(session.priors[ref].C), b_new=bearings(session.priors[name].C)))
    session.done.append(name)
    return None, rels, {"features": 0.}


class WorkerFailureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="mosaic_fault_")
        self.addCleanup(directory.cleanup)
        self.fixture = flow.WorkerFlowTest()
        self.fixture.root = Path(directory.name)
        self.fixture.flight = SimpleNamespace(names=["a0", "a1", "a2"], t=[0., 2., 4.],
            G=np.array([[0., 0., 139.], [42., 0., 139.], [84., 0., 139.]]))
        flow.FakeSession.features, flow.FakeSession.pairs = set(), 0
        orient = patch.object(flow.FakeSession, "orient", known_orientation)
        orient.start()
        self.addCleanup(orient.stop)

    def test_kml_failure_after_png_keeps_the_old_published_artifacts(self):
        original_modules = flow.stub_modules

        def modules():
            result = original_modules()
            write = result["output.img2kml"].write_kml

            def fail_redraw(path, name, href, *args, **kwargs):
                if name == "a0" and not href.endswith("a0_r0.png"):
                    raise OSError("KML replacement unavailable")
                return write(path, name, href, *args, **kwargs)

            result["output.img2kml"].write_kml = fail_redraw
            return result

        with patch.object(flow, "stub_modules", modules):
            state = self.fixture.run_session(["a0", "a1"], assumed_agl=100.)
        first = next(row for row in state.history if row["id"] == "a0" and row.get("png"))
        final = state.records["a0"]
        for key in ("png", "kml", "pose", "ground_alt_enu", "agl_m", "quad", "rect"):
            self.assertEqual(final[key], first[key], key)
        self.assertIn("重投影失败: KML replacement unavailable", final["msg"])
        self.assertEqual(state.records["a1"]["seam"]["ground_ref"], first["ground_alt_enu"])

    def test_broken_pair_archive_does_not_stop_resume_redraw(self):
        self.fixture.run_session(["a0", "a1"])
        pair = self.fixture.root / "work/t/pairs/a1.npz"
        pair.write_bytes(b"interrupted archive")
        # Simulate an interruption after persisting a new ground estimate but
        # before the outstanding redraws reached the manifest.
        options = self.fixture.root / "work/t/session.json"
        saved = json.loads(options.read_text())
        saved["ground_model"]["value"] = saved["ground_alt_enu"] = 25.
        options.write_text(json.dumps(saved))
        with self.assertLogs("realtime.live_mosaic", level="WARNING"):
            state = self.fixture.run_session([], resume=True)
        self.assertEqual(set(state.records), {"a0", "a1"})
        self.assertIn("接缝缓存读取失败", state.records["a1"]["msg"])
        self.assertNotIn("seam", state.records["a1"])
        self.assertTrue(all(row.get("png") for row in state.records.values()))

    def test_dependent_seam_publish_failure_does_not_rollback_reference(self):
        original_publish = flow.State.publish
        failed = []

        def publish(state, record):
            if (record["id"] == "a1" and abs(record.get("seam", {}).get("ground_ref", -1.) - 13.) < 1e-9
                    and "a1" in state.records and not failed):
                failed.append(record["rev"])
                raise OSError("dependent manifest temporarily unavailable")
            return original_publish(state, record)

        with patch.object(flow.State, "publish", publish), self.assertLogs("realtime.live_mosaic", level="WARNING"):
            state = self.fixture.run_session(["a0", "a1"], assumed_agl=100.)
        self.assertEqual(len(failed), 1)
        reference = state.records["a0"]
        self.assertEqual(reference["status"], "pair_aligned_ref")
        self.assertAlmostEqual(reference["pose"]["yaw"], 90.)
        self.assertAlmostEqual(reference["ground_alt_enu"], 13., delta=1e-9)
        self.assertNotIn("SfM:", reference["msg"])
        dependent = state.records["a1"]
        self.assertIn("接缝更新失败: dependent manifest temporarily unavailable", dependent["msg"])
        self.assertEqual(dependent["seam"]["ground_ref"], reference["ground_alt_enu"])
        for name in state.records:
            revisions = [row["rev"] for row in state.history if row["id"] == name]
            self.assertEqual(revisions, sorted(set(revisions)))

    def test_interrupted_pair_write_preserves_last_complete_archive(self):
        path = self.fixture.root / "pair.npz"
        rays = np.array([[0., 0., 1.]])
        save_pair_bearings(path, "ref", rays, rays)
        before = path.read_bytes()

        def interrupted(stream, **kwargs):
            stream.write(b"partial archive")
            raise OSError("interrupted write")

        with patch("numpy.savez_compressed", interrupted), self.assertRaises(OSError):
            save_pair_bearings(path, "new_ref", rays, rays)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(path.with_suffix(".npz.tmp").exists())
        with np.load(path, allow_pickle=False) as saved:
            self.assertEqual(saved["ref"].item(), "ref")

    def test_main_publish_failure_restores_drawn_height_before_retry(self):
        original_publish = flow.State.publish
        failed = []

        def publish(state, record):
            if record["id"] == "a1" and record["status"] == "pair_aligned" and not failed:
                failed.append(record["rev"])
                raise OSError("main manifest temporarily unavailable")
            return original_publish(state, record)

        with patch.object(flow.State, "publish", publish), self.assertLogs("realtime.live_mosaic", level="ERROR"):
            state = self.fixture.run_session(["a0", "a1"], assumed_agl=100.)
        self.assertEqual(len(failed), 1)
        final = state.records["a1"]
        self.assertIn("SfM: main manifest temporarily unavailable", final["msg"])
        # Once the failed transaction restores the old drawn height, the stale
        # check sees that it still needs redrawing at the measured ground.
        self.assertAlmostEqual(final["ground_alt_enu"], 13., delta=1e-9)
        self.assertEqual(final["seam"]["ground_new"], final["ground_alt_enu"])
        self.assertEqual(final["seam"]["ground_ref"], state.records["a0"]["ground_alt_enu"])
