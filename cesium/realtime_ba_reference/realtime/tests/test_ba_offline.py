"""tools/ba_offline.py on a session written in the live worker's formats (manifest.json + pairs/*.npz)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import ba_offline  # noqa: E402

from realtime.tests.synthetic_ba import Flight2, F_PX, bearings  # noqa: E402


def write_session(root, fl, session="s"):
    """Tiles as the pair-based code published them: heading about right, tilt and ground height off."""
    directory, work = root / "output/live" / session, root / "work" / session
    (work / "pairs").mkdir(parents=True)
    directory.mkdir(parents=True)
    rng = np.random.default_rng(0)
    items = []
    for j, name in enumerate(fl.names):
        R = fl.start_attitude(j).tolist()
        pose = dict(C=fl.G[j].tolist(), R_wc=R)
        items.append(dict(id=name, capture_time=fl.t[j], pose_prior=pose, pose=pose, png="x.png", seq=j + 1,
                          ground_alt_enu=float(fl.ground + rng.normal(0, 8.0)), status="pair_aligned"))
        if j:
            idx, x_ref, x_new = fl.match(j - 1, j)
            np.savez_compressed(work / "pairs" / (name + ".npz"), ref=fl.names[j - 1] + ".JPG",
                                b_ref=bearings(x_ref), b_new=bearings(x_new))
    (directory / "manifest.json").write_text(json.dumps(dict(session=session, items=items)), encoding="utf-8")


class OfflineTest(unittest.TestCase):
    def test_gate_on_a_synthetic_session(self):
        root = Path(tempfile.mkdtemp(prefix="ba_offline_"))
        fl = Flight2(1, strips=3, m=10)
        write_session(root, fl)
        out = ba_offline.run("s", root=root, focal_px=F_PX, calibrate=True)
        json.dumps(out, allow_nan=False)
        self.assertEqual(out["pairs"], 29)
        self.assertGreater(out["seam_published_m"]["median"], 3.0)          # what the pair-based tiles look like
        self.assertLess(out["seam_adjusted_m"]["median"], 0.8)
        self.assertLess(out["seam_adjusted_m"]["p90"], 2.0)
        self.assertTrue(out["gate"]["passed"])
        self.assertAlmostEqual(out["ground"]["height_enu"], fl.ground, delta=0.04 * 126)
        self.assertGreater(out["ground"]["single_pair_heights"]["max"] - out["ground"]["single_pair_heights"]["median"], 3.0)
        self.assertIn("k1", out["calibration"])


if __name__ == "__main__":
    unittest.main()
