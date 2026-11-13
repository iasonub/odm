import json
from pathlib import Path
import tempfile
import threading
import unittest

from realtime.state import State


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = State("test", self.temp.name)

    def test_publish_revision_snapshot_and_resume(self):
        first = self.state.publish({"id": "one", "rev": 0, "status": "prior",
                                    "source_key": "sample.jpg", "fingerprint": {"sha1": "abc"},
                                    "complete": False})
        self.state.publish({"id": "two", "status": "skipped:no_gps"})
        final = self.state.publish(dict(first, rev=1, status="sfm_window", complete=True))
        self.assertEqual(final["seq"], 3)
        snapshot = self.state.snapshot_since(1)
        self.assertEqual([i["id"] for i in snapshot["items"]], ["two", "one"])
        snapshot["items"][0]["status"] = "mutated"
        self.assertEqual(self.state.status()["counts"]["skipped:no_gps"], 1)
        recovered = State("test", self.temp.name, resume=True)
        self.assertEqual(recovered.snapshot_since(), self.state.snapshot_since())
        self.assertTrue(recovered.source_records()["sample.jpg"]["complete"])
        self.assertEqual(recovered.publish({"id": "three"})["seq"], 4)

    def test_failed_serialization_preserves_snapshot(self):
        self.state.publish({"id": "one", "rev": 1})
        with self.assertRaises(ValueError):
            self.state.publish({"id": "one", "rev": 0})
        with self.assertRaises(ValueError):
            self.state.publish({"id": "bad", "value": float("nan")})
        self.assertEqual(self.state.snapshot_since()["server_seq"], 1)
        with self.assertRaises(FileExistsError):
            State("test", self.temp.name)
        with self.assertRaises(ValueError):
            State("wrong-session", self.temp.name, resume=True)

    def test_waiting_scale_and_multiple_reprojections(self):
        self.state.publish(dict(id="one", rev=0, status="waiting_scale", complete=False))
        self.assertNotIn("png", self.state.snapshot_since()["items"][0])
        for rev in (1, 2, 5):
            self.state.publish(dict(id="one", rev=rev, status="pair_aligned_ref", png="tile_r%d.png" % rev,
                                    ground_alt_enu=13.2, ground_src="sfm_seam", ground_settled=True, agl_m=126.,
                                    ground_pairs=[dict(ref="two", ground_alt_enu=13.1)],
                                    seam=dict(median_m=.8, p90_m=1.3), rel=[dict(geom=dict(ok=True))]))
        saved = json.loads(self.state.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["items"][0]["rev"], 5)
        self.assertEqual(self.state.status()["counts"], {"pair_aligned_ref": 1})

    def test_runtime_json_validation_and_isolation(self):
        timing = {"warp": 2.0}
        self.state.set_runtime(ground_pairs=5, ground_spread_m=None, last_timing_ms=timing)
        timing["warp"] = float("nan")
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                self.state.set_runtime(ground_spread_m=bad)
        self.assertIsNone(self.state.status()["ground_spread_m"])
        self.assertEqual(self.state.status()["last_timing_ms"], {"warp": 2.0})
        json.dumps(self.state.status(), allow_nan=False)

    def test_concurrent_publish_atomic_manifest(self):
        threads = [threading.Thread(target=self.state.publish,
                                   args=({"id": str(i), "status": "prior"},)) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        stored = json.loads((Path(self.temp.name) / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["server_seq"], 12)
        self.assertEqual(len(stored["items"]), 12)
        self.assertFalse((Path(self.temp.name) / "manifest.json.tmp").exists())
        self.state.set_runtime(queue_length=2)
        self.assertEqual(self.state.status()["queue_length"], 2)
