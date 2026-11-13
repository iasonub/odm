import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from realtime.state import State
from realtime.watcher import Watcher, check_complete, copy_event


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = SimpleNamespace(pattern="*.JP*G", stable_polls=2, write_timeout_s=30)
        decode = patch("realtime.watcher._decodable", return_value=True)
        decode.start()
        self.addCleanup(decode.stop)

    def jpeg(self, name, data=b"content"):
        path = self.root / name
        path.write_bytes(b"\xff\xd8" + data + b"\xff\xd9")
        return path

    def test_stable_complete_deduplicated_and_ascii_copy(self):
        self.jpeg("照片 image.jpeg")
        self.jpeg("other.JPG")
        self.jpeg("ignored.jpXXXg")
        self.jpeg(".temporary.JPG")
        watcher = Watcher(self.root, self.cfg)
        self.assertEqual(watcher.scan(), [])
        events = watcher.scan()
        self.assertEqual(len(events), 2)
        self.assertEqual(watcher.scan(), [])
        for event in events:
            self.assertTrue(event.id.isascii())
            output = copy_event(event, self.root / "output")
            self.assertEqual(output.read_bytes(), event.path.read_bytes())

    def test_slow_write_and_timeout_across_changes(self):
        path = self.root / "slow.JPG"
        cache = {}
        path.write_bytes(b"\xff\xd8partial")
        self.assertEqual(check_complete(path, cache, self.cfg, now=0), "wait")
        self.assertEqual(check_complete(path, cache, self.cfg, now=1), "wait")
        path.write_bytes(b"\xff\xd8complete\xff\xd9")
        self.assertEqual(check_complete(path, cache, self.cfg, now=2), "wait")
        self.assertEqual(check_complete(path, cache, self.cfg, now=3), "ok")
        path.write_bytes(b"\xff\xd8another-change")
        self.assertEqual(check_complete(path, cache, self.cfg, now=31), "timeout")

    def test_overwrite_with_identical_stat_is_detected_by_hash(self):
        path = self.jpeg("flight.JPG", b"aaaa")
        watcher = Watcher(self.root, self.cfg)
        watcher.scan()
        first = watcher.scan()[0]
        previous = path.stat()
        self.jpeg("flight.JPG", b"bbbb")
        os.utime(str(path), ns=(previous.st_atime_ns, previous.st_mtime_ns))
        watcher.scan()
        second = watcher.scan()[0]
        self.assertEqual(second.id, "flight__v2")
        self.assertEqual(second.replaces, first.id)
        with self.assertRaises(OSError):
            copy_event(first, self.root / "output")

    def test_resume_finished_skipped_inflight_requeued(self):
        self.jpeg("complete.JPG")
        self.jpeg("inflight.JPG")
        state = State("s", self.root / "session")
        watcher = Watcher(self.root, self.cfg, state)
        watcher.scan()
        for event in watcher.scan():
            state.publish({"id": event.id, "source_key": event.source_key,
                           "fingerprint": event.fingerprint, "complete": event.id == "complete"})
        recovered = State("s", self.root / "session", resume=True)
        watcher = Watcher(self.root, self.cfg, recovered)
        watcher.scan()
        events = watcher.scan()
        self.assertEqual([e.id for e in events], ["inflight"])
        self.assertIsNone(events[0].replaces)

    def test_capture_order_and_non_image_record(self):
        self.jpeg("first.JPG")
        self.jpeg("second.JPG")
        (self.root / "fake.JPG").write_text("not a jpeg")
        watcher = Watcher(self.root, self.cfg)
        watcher.scan()
        with patch("realtime.watcher.capture_time", side_effect=lambda p: 20 if p.stem == "first" else 10):
            events = watcher.scan()
        valid = [e for e in events if not e.error]
        self.assertEqual([e.id for e in valid], ["second", "first"])
        self.assertEqual([e.error for e in events if e.error], ["not_image"])

    def test_deleted_partial_file_does_not_block_idle_shutdown(self):
        path = self.jpeg("removed.JPG")
        watcher = Watcher(self.root, self.cfg)
        watcher.scan()
        self.assertEqual(watcher.pending_count, 1)
        path.unlink()
        events = watcher.scan()
        self.assertEqual([e.error for e in events], ["gone"])
        self.assertEqual(watcher.pending_count, 0)
        self.assertEqual(watcher.scan(), [])
