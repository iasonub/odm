"""State persistence: O(1) journal per publication, periodic manifest, resume from both."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from realtime.state import State


def record(i, rev=0):
    return dict(id="img%04d" % i, rev=rev, status="prior", source_key="/in/%d.JPG" % i, fingerprint="fp%d" % i,
                capture_time=float(i), complete=True, pose=dict(C=[1.0, 2.0, 3.0], R_wc=[[1, 0, 0], [0, 1, 0], [0, 0, 1]]))


class StateJournalTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="state_journal_"))

    def test_publication_is_durable_without_rewriting_the_manifest(self):
        state = State("s", self.dir, compact_interval_s=3600)
        for i in range(5):
            state.publish(record(i))
        self.assertFalse((self.dir / "manifest.json").exists())                 # nothing compacted yet
        self.assertEqual(len((self.dir / "manifest.journal.jsonl").read_text(encoding="utf-8").splitlines()), 5)
        resumed = State("s", self.dir, resume=True)                             # simulated crash: no close()
        self.assertEqual(resumed.status()["total"], 5)
        self.assertEqual(len(resumed.source_records()), 5)
        self.assertEqual(len(json.loads((self.dir / "manifest.json").read_text(encoding="utf-8"))["items"]), 5)
        self.assertFalse((self.dir / "manifest.journal.jsonl").exists())

    def test_close_writes_the_complete_manifest(self):
        state = State("s", self.dir, compact_interval_s=3600)
        state.publish(record(1))
        state.publish(record(1, rev=1))
        state.close()
        saved = json.loads((self.dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([(i["id"], i["rev"]) for i in saved["items"]], [("img0001", 1)])
        self.assertEqual(saved["server_seq"], 2)

    def test_torn_last_line_is_ignored(self):
        state = State("s", self.dir, compact_interval_s=3600)
        state.publish(record(1))
        state.publish(record(2))
        with (self.dir / "manifest.journal.jsonl").open("a", encoding="utf-8") as stream:
            stream.write('{"item": {"id": "img0003", "seq": 3, "re')             # power loss in the middle of a line
        resumed = State("s", self.dir, resume=True)
        self.assertEqual(resumed.status()["total"], 2)
        self.assertEqual(resumed.publish(record(3))["seq"], 3)

    def test_periodic_compaction_and_cost(self):
        state = State("s", self.dir, compact_interval_s=0.0)                    # compact on every publication
        state.publish(record(1))
        self.assertTrue((self.dir / "manifest.json").exists())
        fast = State("f", Path(tempfile.mkdtemp(prefix="state_journal_")), compact_interval_s=3600)
        for i in range(400):
            fast.publish(record(i))
        start = time.perf_counter()
        for i in range(400, 420):
            fast.publish(record(i))
        self.assertLess((time.perf_counter() - start) / 20, 0.02)               # does not grow with the session

    def test_new_session_refuses_existing_journal(self):
        State("s", self.dir, compact_interval_s=3600).publish(record(1))
        with self.assertRaises(FileExistsError):
            State("s", self.dir)


if __name__ == "__main__":
    unittest.main()
