"""Recovery across manifest, work images, watcher and the orientation queue."""
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from realtime.config import Config
from realtime.live_mosaic import restore_work
from realtime.pose import Pose, R_wc_from_ypr
from realtime.state import State, load_manifest
from realtime.watcher import Watcher, fingerprint


class FakeSession:
    def __init__(self):
        self.done, self.priors, self.calls = [], {}, []
        self.data = SimpleNamespace(features_exist=lambda name: True)

    def ingest(self, path, capture_time):
        self.calls.append(path.name)
        if path.read_bytes() == b"corrupt":
            raise ValueError("corrupt cached image")
        prior = Pose([0, 0, 100], R_wc_from_ypr(0, -90, 0), 100, 120, capture_time)
        self.priors[path.name] = prior
        return path.name, {}, prior, 1000.


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "work"
        (self.work / "images").mkdir(parents=True)
        self.watch = self.root / "watch"
        self.watch.mkdir()
        self.state = State("test", self.root / "output")
        self.cfg = Config()

    def add_record(self, name, complete=False, corrupt=False, source_exists=True, copy_exists=True):
        source = self.watch / (name + ".JPG")
        source.write_bytes(b"\xff\xd8fake\xff\xd9")
        mark = fingerprint(source)
        if not source_exists:
            source.unlink()
        if copy_exists:
            (self.work / "images" / source.name).write_bytes(b"corrupt" if corrupt else b"saved image")
        prior = {"C": [0, 0, 100], "R_wc": R_wc_from_ypr(38, -90, 0).tolist(), "src": "nadir_assumed"}
        self.state.publish(dict(id=name, source_key=str(source.resolve()), fingerprint=mark,
                                complete=complete, rev=1 if complete else 0, status="prior",
                                pose_prior=prior, pose=prior, capture_time=10, arrival_time=time.time()-100,
                                png="/old_prior.png", timing_ms={}, rel=[], msg=""))
        return source

    def reopen(self):
        before = load_manifest(self.root / "output")
        state = State("test", self.root / "output", resume=True)
        self.assertEqual(state.snapshot_since()["items"], before["items"])
        self.assertTrue(state.path.exists())
        self.assertFalse(state.journal.exists())
        return state, Watcher(self.watch, self.cfg, state)

    def restore(self, state, session, watcher):
        self.tiles, self.order = {}, []
        return restore_work(state, session, self.work, watcher, self.tiles, self.order)

    def test_inflight_uses_copy_after_original_removed(self):
        self.add_record("inflight", source_exists=False)
        state, watcher = self.reopen()
        session = FakeSession()
        corrected, jobs = self.restore(state, session, watcher)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0][1], "inflight.JPG")
        self.assertEqual(jobs[0][0]["rev"], 0)
        self.assertGreater(jobs[0][0]["resumed_at"], jobs[0][0]["arrival_time"])
        np.testing.assert_allclose(session.priors["inflight.JPG"].R, R_wc_from_ypr(38, -90, 0))
        self.assertEqual(watcher.scan(), [])
        self.assertTrue(state.status()["busy"])
        self.assertEqual(self.order, ["inflight.JPG"])
        self.assertEqual(self.tiles["inflight.JPG"]["record"]["png"], "/old_prior.png")

    def test_recovered_source_is_not_queued_twice_but_overwrite_is(self):
        source = self.add_record("inflight")
        state, watcher = self.reopen()
        _, jobs = self.restore(state, FakeSession(), watcher)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(watcher.scan(), [])
        self.assertEqual(watcher.scan(), [])
        source.write_bytes(b"\xff\xd8different image\xff\xd9")
        with patch("realtime.watcher._decodable", return_value=True):
            self.assertEqual(watcher.scan(), [])
            events = watcher.scan()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].id, "inflight__v2")

    def test_corrupt_completed_reference_does_not_block_other_jobs(self):
        self.add_record("broken", complete=True, corrupt=True)
        self.add_record("good", complete=True)
        self.add_record("inflight", source_exists=False)
        state, watcher = self.reopen()
        session = FakeSession()
        with self.assertLogs("realtime.live_mosaic", level="WARNING"):
            corrected, jobs = self.restore(state, session, watcher)
        self.assertEqual(session.done, ["good.JPG"])
        self.assertEqual(len(jobs), 1)
        self.assertNotIn("broken.JPG", corrected)
        self.assertEqual(len(state.status()["resume_warnings"]), 1)

    def test_missing_source_and_copy_finishes_as_gone(self):
        self.add_record("lost", source_exists=False, copy_exists=False)
        state, watcher = self.reopen()
        _, jobs = self.restore(state, FakeSession(), watcher)
        self.assertEqual(len(jobs), 0)
        record = state.snapshot_since(0)["items"][0]
        self.assertTrue(record["complete"])
        self.assertEqual(record["status"], "skipped:gone")
        self.assertEqual(record["rev"], 1)

    def test_delete_during_capture_time_does_not_stop_scanning(self):
        source = self.watch / "race.JPG"
        source.write_bytes(b"\xff\xd8fake\xff\xd9")
        watcher = Watcher(self.watch, self.cfg)
        self.assertEqual(watcher.scan(), [])

        def disappear(path):
            path.unlink()
            raise FileNotFoundError(str(path))

        with patch("realtime.watcher._decodable", return_value=True), patch("realtime.watcher.capture_time", side_effect=disappear):
            events = watcher.scan()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].error, "gone")
        self.assertEqual(watcher.pending_count, 0)
