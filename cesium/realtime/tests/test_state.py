import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from realtime.state import State, load_manifest, _open_journal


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
        saved = load_manifest(self.temp.name)
        self.assertEqual(saved["items"][0]["rev"], 5)
        self.assertEqual(self.state.status()["counts"], {"pair_aligned_ref": 1})
        self.state.close()
        self.assertEqual(json.loads(self.state.path.read_text(encoding="utf-8")), saved)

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

    def test_transient_manifest_lock_retries_atomic_replace(self):
        replace = os.replace
        calls = []
        def temporarily_locked(source, destination):
            calls.append((source, destination))
            if len(calls) == 1:
                raise PermissionError("manifest temporarily open without share-delete")
            return replace(source, destination)
        with patch("realtime.state.os.replace", side_effect=temporarily_locked), \
                patch("realtime.state.time.sleep") as sleep:
            published = self.state.publish(dict(id="one", rev=0, status="waiting_scale"))
            self.state.compact()
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(.01)
        saved = json.loads(self.state.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["items"], [published])
        self.assertFalse(self.state.path.with_suffix(".json.tmp").exists())

    def test_persistent_manifest_lock_preserves_journal_and_old_snapshot(self):
        self.state.publish(dict(id="one", rev=0, source_key="one.JPG", fingerprint={"sha1": "old"}))
        self.state.compact()
        manifest = self.state.path.read_bytes()
        published = self.state.publish(dict(id="two", rev=1, source_key="two.JPG", fingerprint={"sha1": "new"}))
        with patch("realtime.state.os.replace", side_effect=PermissionError("locked")) as replace, \
                patch("realtime.state.time.monotonic", side_effect=[0., 0., .1, .3, .5]), \
                patch("realtime.state.time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                self.state.compact()
        self.assertEqual(replace.call_count, 4)
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), .5)
        self.assertEqual(self.state.path.read_bytes(), manifest)
        self.assertEqual(published["seq"], 2)
        self.assertEqual(load_manifest(self.temp.name)["items"][-1], published)
        recovered = State("test", self.temp.name, resume=True)
        self.assertEqual(recovered.snapshot_since(), self.state.snapshot_since())
        self.assertFalse(self.state.journal.exists())

    def test_transient_journal_lock_retries(self):
        calls = []
        def temporarily_locked(path):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError("journal temporarily locked")
            return _open_journal(path)
        with patch("realtime.state._open_journal", side_effect=temporarily_locked), \
                patch("realtime.state.time.sleep") as sleep:
            record = self.state.publish(dict(id="one"))
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(.01)
        self.assertEqual(load_manifest(self.temp.name)["items"], [record])

    def test_persistent_journal_lock_rolls_back_memory_cursor_and_sources(self):
        self.state.publish(dict(id="one", source_key="one.JPG", fingerprint="old"))
        self.state._close_journal()
        before, sources = self.state.snapshot_since(), self.state.source_records()
        journal = self.state.journal.read_bytes()
        with patch("realtime.state._open_journal", side_effect=PermissionError("locked")) as opening, \
                patch("realtime.state.time.monotonic", side_effect=[0., 0., .1, .3, .5]), \
                patch("realtime.state.time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                self.state.publish(dict(id="two", source_key="two.JPG", fingerprint="new"))
        self.assertEqual(opening.call_count, 4)
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), .5)
        self.assertEqual(self.state.snapshot_since(), before)
        self.assertEqual(self.state.source_records(), sources)
        self.assertEqual(self.state.journal.read_bytes(), journal)
        self.assertEqual(self.state.publish(dict(id="two"))["seq"], 2)

    def test_failed_fsync_removes_unconfirmed_line(self):
        self.state.publish(dict(id="one", source_key="one.JPG", fingerprint="old"))
        before, sources = self.state.snapshot_since(), self.state.source_records()
        journal, fsync = self.state.journal.read_bytes(), os.fsync
        calls = []
        def fail_once(fd):
            calls.append(fd)
            if len(calls) == 1:
                raise OSError("disk write failed")
            return fsync(fd)
        with patch("realtime.state.os.fsync", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.state.publish(dict(id="two", source_key="two.JPG", fingerprint="new"))
        self.assertEqual(self.state.snapshot_since(), before)
        self.assertEqual(self.state.source_records(), sources)
        self.assertEqual(self.state.journal.read_bytes(), journal)
        self.assertEqual(load_manifest(self.temp.name)["items"], before["items"])

    def test_load_manifest_is_read_only_and_resume_removes_old_torn_tail(self):
        first = self.state.publish(dict(id="one"))
        old_line = self.state.journal.read_bytes()
        self.state.compact()
        self.state.journal.write_bytes(old_line + b'{"item": {"id": "broken"')
        manifest, journal = self.state.path.read_bytes(), self.state.journal.read_bytes()
        self.assertEqual(load_manifest(self.temp.name)["items"], [first])
        self.assertEqual(self.state.path.read_bytes(), manifest)
        self.assertEqual(self.state.journal.read_bytes(), journal)
        recovered = State("test", self.temp.name, resume=True)
        self.assertFalse(self.state.journal.exists())
        second = recovered.publish(dict(id="two"))
        self.assertEqual(second["seq"], 2)
        self.assertEqual(State("test", self.temp.name, resume=True).snapshot_since()["items"], [first, second])

    def test_load_manifest_rejects_middle_corruption_and_nonfinite_snapshot(self):
        self.state.publish(dict(id="one"))
        line = self.state.journal.read_bytes()
        self.state.journal.write_bytes(line + b'broken\n' + line)
        with self.assertRaisesRegex(ValueError, "non-final"):
            load_manifest(self.temp.name)
        self.state.journal.unlink()
        for token in ("NaN", "Infinity", "-Infinity", "1e999"):
            self.state.path.write_text('{"session":"test","items":[],"bad":' + token + '}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "non-finite"):
                load_manifest(self.temp.name)

    def test_load_manifest_replays_durable_publication_after_compaction_race(self):
        self.state.publish(dict(id="one"))
        self.state.compact()
        second = self.state.publish(dict(id="two"))
        original_read_bytes = Path.read_bytes
        def compact_before_journal_read(path):
            if path == self.state.journal:
                self.state.compact()
            return original_read_bytes(path)
        with patch("realtime.state.Path.read_bytes", autospec=True, side_effect=compact_before_journal_read):
            loaded = load_manifest(self.temp.name)
        self.assertEqual(loaded["server_seq"], 2)
        self.assertEqual(loaded["items"][-1], second)

    def test_concurrent_publish_atomic_manifest(self):
        threads = [threading.Thread(target=self.state.publish,
                                   args=({"id": str(i), "status": "prior"},)) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        stored = load_manifest(self.temp.name)
        self.assertEqual(stored["server_seq"], 12)
        self.assertEqual(len(stored["items"]), 12)
        self.state.close()
        self.assertEqual(json.loads(self.state.path.read_text(encoding="utf-8")), stored)
        self.assertFalse((Path(self.temp.name) / "manifest.json.tmp").exists())
        self.state.set_runtime(queue_length=2)
        self.assertEqual(self.state.status()["queue_length"], 2)
