"""Decision flow on a synthetic lawn-mower flight: no attitude metadata, no height metadata."""
import unittest

import numpy as np

from realtime import pair_geometry as pg
from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.pose import (Pose, Rel, R_wc_from_ypr, decide_ex, settle_pair, select_candidates, rotation_angle,
                           PRIOR_LIKE)
from realtime.tests.synthetic import Flight, TX, TY


def fly(fl, cfg):
    """Mirrors what live_mosaic does per image, without OpenSfM, rendering or threads."""
    ground = GroundModel(cfg.ground_window, cfg.reproject_tol_m, cfg.reproject_tol_frac, cfg.ground_stable_pairs)
    priors, corrected, statuses, done = {}, {}, {}, []
    index = {n: i for i, n in enumerate(fl.names)}
    for i, name in enumerate(fl.names):
        yaw = 0.0
        if priors:                                        # same guess as Session.ingest: nadir + track direction
            prev = min(priors.values(), key=lambda p: abs(p.capture_time - fl.t[i]))
            move = fl.G[i][:2] - prev.C[:2]
            yaw = np.degrees(np.arctan2(move[0], move[1]))
        prior = Pose(fl.G[i], R_wc_from_ypr(yaw, -90, 0), 0.0, 0.0, fl.t[i], "nadir_assumed")
        priors[name], corrected[name] = prior, prior
        statuses[name] = "prior" if ground.known else "waiting_scale"
        footprint = None
        if ground.known:
            agl = prior.C[2] - ground.value
            footprint = (agl, agl * 2 * TX, agl * 2 * TY)
        rels = []
        for ref in select_candidates(name, done, priors, cfg, footprint=footprint):
            b_ref, b_new = fl.match(index[ref], i)
            if len(b_ref) < cfg.min_rel_inliers:
                continue
            R, t = fl.relative(index[ref], i)
            rel = Rel(ref, len(b_ref), len(b_ref), "5_point", R, t, None, None, b_ref, b_new)
            geom = pg.estimate_pair_geometry(b_ref, b_new, R, t, priors[ref].C, prior.C,
                                             R_rel_expected=prior.R @ priors[ref].R.T)
            rel.geom = geom if geom["ok"] else None
            rels.append(rel)
        status, C, R, used = decide_ex(prior, None, rels, None, corrected, cfg, priors=priors)
        corrected[name] = Pose(C, R, 0.0, 0.0, prior.capture_time, prior.src)
        info = settle_pair(status, C, R, used, rels, corrected, priors, statuses, ground, cfg)
        statuses.update(info["realigned"])
        statuses[name] = status
        done.append(name)
    return ground, statuses, corrected


def seams(fl, corrected, ground_alt):
    along, across = [], []
    for i in range(len(fl.names)):
        for j in range(i + 1, len(fl.names)):
            same = fl.names[i][0] == fl.names[j][0]
            if not ((same and j == i + 1) or (not same and abs(fl.C[i][0] - fl.C[j][0]) < 1.0)):
                continue
            b1, b2 = fl.match(i, j)
            if len(b1) < 30:
                continue
            a, b = corrected[fl.names[i]], corrected[fl.names[j]]
            (along if same else across).append(pg.seam_error(a.R, a.C, b.R, b.C, ground_alt, b1, b2)["median"])
    return np.array(along), np.array(across)


class FlowTest(unittest.TestCase):
    def test_two_strips_fixed_tilted_camera(self):
        for seed in (1, 2, 3):
            fl = Flight(seed, strips=2, m=7, mount_pitch=6.0, crab=3.0)
            ground, statuses, corrected = fly(fl, Config())
            self.assertEqual(ground.src, "sfm_seam")
            self.assertAlmostEqual(ground.value, fl.ground, delta=0.03 * 126)        # scale within 3 %
            self.assertFalse([n for n, s in statuses.items() if s in PRIOR_LIKE], statuses)
            err = [rotation_angle(corrected[n].R @ fl.R[i].T) for i, n in enumerate(fl.names)]
            self.assertLess(max(err), 3.0)                                            # includes both first images
            along, across = seams(fl, corrected, ground.value)
            self.assertLess(np.median(along), 1.0)
            self.assertLess(np.median(across), 1.5)

    def test_old_behaviour_would_fail_the_same_check(self):
        """Nadir + track heading with a *perfect* ground height is not enough for a tilted fixed camera."""
        fl = Flight(1, strips=2, m=7, mount_pitch=6.0, crab=3.0)
        naive = {}
        for i, n in enumerate(fl.names):
            j = i if i % 7 else i + 1
            d = fl.G[j] - fl.G[j - 1]
            naive[n] = Pose(fl.G[i], R_wc_from_ypr(np.degrees(np.arctan2(d[0], d[1])), -90, 0))
        along, across = seams(fl, naive, fl.ground)
        self.assertGreater(np.median(across), 10.0)

    def test_scale_unknown_until_first_pair(self):
        fl = Flight(5, strips=1, m=3)
        cfg = Config()
        ground, statuses, corrected = fly(fl, cfg)
        self.assertEqual(statuses[fl.names[0]], "pair_aligned_ref")     # first image fixed by the second one
        self.assertTrue(ground.known)


if __name__ == "__main__":
    unittest.main()
