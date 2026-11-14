import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import replay
from realtime.state import State


class ReplayTests(unittest.TestCase):
    def test_run_live_passes_assumed_agl_and_reports_after_worker_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "src", Path(directory) / "dst"
            source.mkdir()
            (source / "one.JPG").write_bytes(b"jpeg fixture")
            with patch.object(replay.subprocess, "Popen") as popen, \
                    patch.object(replay, "wait_ready") as ready, \
                    patch.object(replay, "print_summary") as report, patch("sys.stdout", new_callable=io.StringIO):
                process = popen.return_value
                process.poll.return_value = None
                def finish(**kwargs):
                    process.poll.return_value = 0
                    return 0
                process.wait.side_effect = finish
                result = replay.main(["--src", str(source), "--dst", str(target), "--run-live", "--session", "new",
                                      "--assumed-agl", "100", "--port", "8083"])
                self.assertEqual(result, 0)
                command = popen.call_args[0][0]
                self.assertEqual(command[command.index("--assumed-agl") + 1], "100.0")
                self.assertEqual(command[command.index("--port") + 1], "8083")
                ready.assert_called_once()
                report.assert_called_once_with(replay.ROOT / "output/live/new/manifest.json")
                process.terminate.assert_not_called()
                self.assertEqual((target / "one.JPG").read_bytes(), b"jpeg fixture")

    def test_height_option_cannot_silently_change_existing_worker(self):
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as error:
                replay.main(["--src", ".", "--dst", "incoming", "--assumed-agl", "100"])
        self.assertEqual(error.exception.code, 2)

    def test_summary_includes_ba_acceptance_from_uncompacted_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            state = State("replay_fixture", directory, compact_interval_s=100000)
            state.publish(dict(id="a", rev=0, status="ba_window", ba=dict(ok=True, gps_shift_m=.2)))
            state.publish(dict(id="b", rev=0, status="prior", ba=dict(ok=False, reason="reprojection")))
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                replay.print_summary(Path(directory) / "manifest.json")
            summary = json.loads(output.getvalue())
            self.assertEqual(summary["total"], 2)
            self.assertEqual(summary["ba"]["acceptance_rate"], .5)
            self.assertEqual(summary["ba_window_fraction"], .5)
            state.close()
