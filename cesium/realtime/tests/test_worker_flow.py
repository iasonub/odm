"""The worker loop of live_mosaic.py, end to end, on a synthetic flight (no OpenSfM, no image files, no browser).

Replaced by stubs: footprint, state, watcher, server, output.img2kml and the OpenSfM calls of Session.
Real code under test: live_mosaic.run(), pose.py, pair_geometry.py, ground_model.py and the OpenSfM-free
parts of Session (_init_ground, agl, footprint, _georeference_pair).
"""
import argparse
import copy
import json
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from realtime import live_mosaic, osfm_session
from realtime import pair_geometry as pg
from realtime import window_ba
from realtime.config import Config
from realtime.ground_model import GroundModel
from realtime.pose import Pose, Rel, R_wc_from_ypr, ypr_from_R_wc, select_candidates, rotation_angle
from realtime.state import _retry_permission
from realtime.tests.synthetic import Flight, F_PX, bearings

LAT0, LON0 = 33.317, 120.291
M_LAT, M_LON = 111320.0, 111320.0 * np.cos(np.radians(LAT0))


class Reference:
    lat, lon, alt = LAT0, LON0, 0.0

    def to_lla(self, x, y, z):
        return LAT0 + y / M_LAT, LON0 + x / M_LON, z

    def to_topocentric(self, lat, lon, alt):
        return np.array([(lon - LON0) * M_LON, (lat - LAT0) * M_LAT, alt])


class FootprintError(Exception):
    pass


def footprint_enu(R, C, ground_alt, focal, w, h, cfg):
    if C[2] - ground_alt < cfg.min_agl_m:
        raise FootprintError("agl")
    corners = {}
    for key, (u, v) in dict(ul=(-w / 2, -h / 2), ur=(w / 2, -h / 2), lr=(w / 2, h / 2), ll=(-w / 2, h / 2)).items():
        ray = np.asarray(R).T @ np.array([u / focal, v / focal, 1.0])
        if ray[2] >= 0:
            raise FootprintError("ray")
        k = (C[2] - ground_alt) / -ray[2]
        corners[key] = (C[0] + k * ray[0], C[1] + k * ray[1])
    return corners


def warp_to_geographic(image, ll, max_side):
    lat, lon = [v[0] for v in ll.values()], [v[1] for v in ll.values()]
    return None, (min(lon), min(lat), max(lon), max(lat)), (16, 16)


class State:
    """Keeps every published record; the real state file is JSON, so numpy values, inf and NaN must fail here."""
    last = None

    def __init__(self, session_id, output, resume=False, compact_interval_s=5.0):
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.file = self.output / "state.json"
        self.records, self.history, self.runtime = {}, [], {}
        if resume and self.file.exists():
            self.records = json.loads(self.file.read_text())
        State.last = self

    def publish(self, record):
        text = json.dumps(record, allow_nan=False)
        self.records[record["id"]] = json.loads(text)
        self.history.append(json.loads(text))
        self.file.write_text(json.dumps(self.records))

    def set_runtime(self, **kw):
        json.dumps(kw, allow_nan=False)
        self.runtime.update(kw)

    def snapshot_since(self, rev):
        return {"items": [copy.deepcopy(r) for r in self.records.values()]}

    def status(self):
        return dict(self.runtime)

    def close(self):
        pass


class Watcher:
    feed = []

    def __init__(self, watch, cfg, state):
        pass

    def scan(self):
        return [Watcher.feed.pop(0)] if Watcher.feed else []

    def mark_seen(self, key, fingerprint):
        pass

    pending_count = property(lambda self: len(Watcher.feed))


def copy_event(event, directory):
    path = Path(directory) / (event.id + ".JPG")
    path.write_bytes(b"jpg")
    return path


def stub_modules():
    def module(name, **members):
        mod = types.ModuleType(name)
        mod.__dict__.update(members)
        return mod
    server = types.SimpleNamespace(serve_forever=lambda: None, shutdown=lambda: None, server_close=lambda: None)
    kml = module("output.img2kml", write_kml=lambda path, *a, **k: Path(path).write_text("kml"))
    return {
        "realtime.footprint": module("realtime.footprint", footprint_enu=footprint_enu, warp_to_geographic=warp_to_geographic,
                                     FootprintError=FootprintError, read_image=lambda path: None,
                                     write_png=lambda path, image: Path(path).write_bytes(b"png")),
        "realtime.state": module("realtime.state", State=State, _retry_permission=_retry_permission),
        "realtime.watcher": module("realtime.watcher", Watcher=Watcher, copy_event=copy_event),
        "realtime.server": module("realtime.server", make_server=lambda root, state, port: server),
        "output": module("output", img2kml=kml),
        "output.img2kml": kml,
    }


class Camera:
    def pixel_bearing_many(self, points):
        return bearings(np.asarray(points, dtype=float))


class FakeSession(osfm_session.Session):
    """Session without OpenSfM: metadata and matches come from the synthetic flight."""
    flight, features, pairs = None, set(), 0
    last, weak_names, attitude_metadata = None, set(), False

    def __init__(self, directory, cfg, ground_alt=None):
        self.directory, self.cfg = Path(directory), cfg
        self.owner = threading.get_ident()
        self.reference = Reference()
        self.ground = GroundModel(cfg.ground_window, cfg.reproject_tol_m, cfg.reproject_tol_frac, cfg.ground_stable_pairs)
        self._ground_argument, self.mount = ground_alt, None
        self.priors, self.exifs, self.cameras, self.focals, self.track_yaw_ok = {}, {}, {}, {}, {}
        self.done, self.last_errors = [], []
        self.matching = types.SimpleNamespace(clear_cache=lambda: None)
        self.data = types.SimpleNamespace(features_exist=lambda name: name in FakeSession.features)
        self._ba_engines = {}
        self.engine = None
        FakeSession.last = self

    def ba_engine(self, focal_px, camera=None):
        self.engine = super().ba_engine(focal_px, camera=camera)
        return self.engine

    def ingest(self, path, capture_time=0):
        self._check_thread()
        name = Path(path).name
        i = self.flight.names.index(name.split(".")[0])
        center = np.asarray(self.flight.G[i], dtype=float)
        lat, lon, alt = self.reference.to_lla(*center)
        self._init_ground(dict(latitude=lat, longitude=lon, altitude=alt), None, center)
        shot_time = capture_time or self.flight.t[i]
        yaw, track = 0.0, False
        if self.priors:                                    # same rule as the real ingest()
            previous = min(self.priors.values(), key=lambda p: abs(p.capture_time - shot_time))
            movement = center[:2] - previous.C[:2]
            if shot_time < previous.capture_time:
                movement = -movement
            if np.linalg.norm(movement) > 0.1:
                yaw = np.degrees(np.arctan2(movement[0], movement[1]))
                track = abs(previous.capture_time - shot_time) <= self.cfg.strip_gap_s
            else:
                yaw = ypr_from_R_wc(previous.R)[0]
        self.track_yaw_ok[name] = track
        d = dict(width=2388, height=1592, camera="cam")
        height = float(center[2] - self.ground.value) if self.ground.known else 0.0
        prior = Pose(center, R_wc_from_ypr(yaw, -90, 0), height, height * 1592 / F_PX, shot_time, "nadir_assumed", 3.0)
        if self.attitude_metadata:
            prior = Pose(center, self.flight.R[i], height, height * 1592 / F_PX, shot_time, "opk", 3.0)
        self.priors[name], self.exifs[name], self.focals[name] = prior, d, F_PX
        return name, d, prior, F_PX

    def orient(self, name, yaw_hint=None, max_candidates=None):
        self._check_thread()
        self.last_errors = []
        flight, j = self.flight, self.flight.names.index(name.split(".")[0])
        FakeSession.features.add(name)
        candidates = select_candidates(name, self.done, self.priors, self.cfg, footprint=self.footprint(name), yaw_deg=yaw_hint)
        if name.split(".")[0] in self.weak_names:
            candidates = []
        if max_candidates:
            candidates = candidates[:max_candidates]
        FakeSession.pairs += len(candidates)
        rels, camera = [], Camera()
        for ref in candidates:
            i = flight.names.index(ref.split(".")[0])
            common = np.nonzero(flight.obs[i][1] & flight.obs[j][1])[0][:400]
            if len(common) < 20:
                continue
            p1, p2 = flight.obs[i][0][common], flight.obs[j][0][common]
            baseline = float(np.linalg.norm(self.priors[ref].C[:2] - self.priors[name].C[:2]))
            agl = self.agl(name)
            general = baseline >= self.cfg.min_pair_baseline_m and (agl is None or baseline / max(agl, 1e-6) >= self.cfg.bh_min_rel)
            R = t = None
            if general:
                R, t = flight.relative(i, j)
                R = cv2.Rodrigues(R)[0].ravel()                # OpenSfM returns a rotation vector
            rel = Rel(ref, len(common), len(common), "5_point" if general else "rotation_only", R, t, None)
            if general:
                self._georeference_pair(rel, ref, name, p1, p2, camera, camera, np.arange(len(common)), common, common)
            rel.chain = (ref == candidates[0] and
                         abs(self.priors[ref].capture_time - self.priors[name].capture_time) <= self.cfg.strip_gap_s)
            rels.append(rel)
        if name not in self.done:
            self.done.append(name)
        return None, rels, {"features": 0.0}


class WorkerFlowTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="live_mosaic_test_"))
        FakeSession.features, FakeSession.pairs = set(), 0
        FakeSession.weak_names, FakeSession.attitude_metadata = set(), False
        self.flight = Flight(1, strips=2, m=7, mount_pitch=6.0, crab=3.0)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_session(self, names, session="t", resume=False, ground_alt=None, assumed_agl=0.0, late=0.0, flight=None,
                    ba_enabled=False, backlog_policy="latest", ba_window=None, png_writer=None):
        flight = flight or self.flight
        cfg = Config(ba_enabled=ba_enabled, backlog_policy=backlog_policy)
        if ba_window is not None:
            cfg.ba_window = ba_window
        cfg.poll_interval_s, cfg.assumed_agl_m = 0.01, assumed_agl
        FakeSession.flight = flight
        Watcher.feed = [types.SimpleNamespace(id=n, source_key="/in/" + n + ".JPG", fingerprint="fp" + n, replaces=None,
                                              capture_time=flight.t[flight.names.index(n)],
                                              arrival_time=time.time() - late, error=None) for n in names]
        args = argparse.Namespace(resume=resume, session=session, ground_alt=ground_alt, watch=str(self.root / "in"),
                                  exit_when_idle=0.4, explicit_options=set(), assumed_agl=assumed_agl)
        modules = stub_modules()
        if png_writer is not None:
            modules["realtime.footprint"].write_png = png_writer
        with mock.patch.dict(sys.modules, modules), mock.patch.object(osfm_session, "Session", FakeSession), \
                mock.patch.object(live_mosaic, "ROOT", self.root):
            self.assertEqual(live_mosaic.run(args, cfg), 0)
        return State.last

    def quality(self, state, flight=None):
        """Attitude errors and seam errors of the tiles AS PUBLISHED (own pose, own ground height)."""
        flight = flight or self.flight
        drawn = {k: r for k, r in state.records.items() if r.get("png")}
        attitude = [rotation_angle(np.array(r["pose"]["R_wc"]) @ flight.R[flight.names.index(k)].T) for k, r in drawn.items()]
        along, across, names = [], [], flight.names
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                same = names[i][0] == names[j][0]
                if not ((same and j == i + 1) or (not same and abs(flight.C[i][0] - flight.C[j][0]) < 1.0)):
                    continue
                if names[i] not in drawn or names[j] not in drawn:
                    continue
                b1, b2 = flight.match(i, j)
                if len(b1) < 30:
                    continue
                a, b = drawn[names[i]], drawn[names[j]]
                g1, _ = pg.ground_points(np.array(a["pose"]["R_wc"]), np.array(a["pose"]["C"]), a["ground_alt_enu"], b1)
                g2, _ = pg.ground_points(np.array(b["pose"]["R_wc"]), np.array(b["pose"]["C"]), b["ground_alt_enu"], b2)
                (along if same else across).append(float(np.median(np.linalg.norm(g1 - g2, axis=1))))
        return drawn, np.array(attitude), np.array(along), np.array(across)

    def test_no_height_and_no_attitude_metadata(self):
        state = self.run_session(self.flight.names)
        drawn, attitude, along, across = self.quality(state)
        self.assertEqual(len(drawn), len(self.flight.names))
        self.assertEqual({r["status"] for r in state.records.values()}, {"pair_aligned", "pair_aligned_ref"})
        self.assertEqual(state.runtime["ground_src"], "sfm_seam")
        self.assertAlmostEqual(state.runtime["ground_alt_enu"], self.flight.ground, delta=0.03 * 126)
        self.assertLess(attitude.max(), 3.0)
        self.assertLess(np.median(along), 1.5)
        self.assertLess(np.median(across), 1.5)
        # Nothing is drawn before the scale is known, and nothing is ever drawn with an invented height.
        first = [h for h in state.history if h["id"] == self.flight.names[0]]
        self.assertEqual(first[0]["status"], "waiting_scale")
        self.assertNotIn("png", first[0])
        self.assertTrue(all(h["ground_src"] == "sfm_seam" for h in state.history if h.get("png")))
        self.assertTrue(all(abs(h["agl_m"] - 126) < 8 for h in state.history if h.get("png")))
        revs = [h["rev"] for h in first]
        self.assertEqual(revs, sorted(set(revs)))                      # strictly increasing revisions
        saved = json.loads((self.root / "work" / "t" / "session.json").read_text())
        self.assertEqual(saved["ground_src"], "sfm_seam")
        self.assertGreaterEqual(len(saved["ground_model"]["samples"]), 5)

    def test_assumed_agl_is_provisional(self):
        state = self.run_session(self.flight.names, assumed_agl=100.0)
        first = [h for h in state.history if h["id"] == self.flight.names[0] and h.get("png")]
        self.assertEqual(first[0]["ground_src"], "assumed_agl")
        self.assertAlmostEqual(first[0]["agl_m"], 100.0, delta=1.5)
        self.assertEqual(first[-1]["ground_src"], "sfm_seam")
        self.assertAlmostEqual(first[-1]["agl_m"], 126.0, delta=5.0)
        _, _, along, across = self.quality(state)
        self.assertLess(np.median(along), 1.5)

    def test_fixed_ground_is_never_overwritten(self):
        state = self.run_session(self.flight.names, ground_alt=13.0)
        self.assertEqual(state.runtime["ground_src"], "argument_enu")
        self.assertEqual({round(r["ground_alt_enu"], 6) for r in state.records.values()}, {13.0})
        _, attitude, along, across = self.quality(state)
        self.assertLess(attitude.max(), 3.0)                           # attitude still comes from the pairs
        self.assertLess(np.median(along), 1.5)

    def test_gps_altitude_as_height_above_ground_is_not_enough(self):
        """--ground-alt 0 == 'use the GPS altitude as the flight height': about 10 % too large here."""
        state = self.run_session(self.flight.names, ground_alt=0.0)
        _, _, along, across = self.quality(state)
        self.assertGreater(np.median(along), 3.0)
        self.assertGreater(np.median(across), 3.0)

    def test_resume_keeps_the_ground_model(self):
        self.run_session(self.flight.names[:6])
        state = self.run_session(self.flight.names[6:], resume=True)
        drawn, attitude, along, across = self.quality(state)
        self.assertEqual(len(drawn), len(self.flight.names))
        self.assertEqual(state.runtime["ground_src"], "sfm_seam")
        self.assertLess(np.median(along), 1.5)
        self.assertLess(np.median(across), 1.5)

    def test_old_session_with_invented_height_is_refused(self):
        self.run_session(self.flight.names[:3])
        path = self.root / "work" / "t" / "session.json"
        saved = json.loads(path.read_text())
        saved.update(ground_src="gps_minus_30_assumed")
        path.write_text(json.dumps(saved))
        with self.assertRaises(ValueError):
            self.run_session(self.flight.names[3:], resume=True)

    def test_behind_matches_previous_frame_only(self):
        state = self.run_session(self.flight.names, late=8.0)          # max_lag_s < lag < 3 * max_lag_s
        self.assertEqual(FakeSession.pairs, len(self.flight.names) - 1)
        self.assertTrue(all(not r.get("png") for r in state.history if r["rev"] == 0))
        _, attitude, along, _ = self.quality(state)
        self.assertEqual({r["status"] for r in state.records.values()}, {"pair_aligned", "pair_aligned_ref"})
        self.assertLess(np.median(along), 1.5)

    def test_far_behind_without_reliable_ground_keeps_matching(self):
        state = self.run_session(self.flight.names, late=100.0)
        statuses = [state.records[n]["status"] for n in self.flight.names]
        # Pair-only sfm_seam samples no longer certify reliability. Until a
        # fixed ground or a stable BA chain exists, even a large lag must not
        # skip the adjacent matches that supply scale.
        self.assertNotIn("prior_backlog", statuses)
        self.assertEqual(FakeSession.pairs, len(self.flight.names) - 1)
        _, _, along, _ = self.quality(state)
        self.assertLess(np.median(along), 1.5)

    def test_camera_mounted_backwards_or_sideways(self):
        for crab in (183.0, 93.0):
            flight = Flight(2, strips=3, m=8, mount_pitch=6.0, crab=crab)
            FakeSession.features = set()
            state = self.run_session(flight.names, session="m" + str(int(crab)), flight=flight)
            drawn, attitude, along, across = self.quality(state, flight)
            self.assertEqual(len(drawn), len(flight.names))
            self.assertLess(attitude.max(), 3.0)
            self.assertLess(np.median(along), 1.5)
            self.assertLess(np.median(across), 1.5)

    def test_ba_without_height_or_attitude_updates_old_tiles(self):
        state = self.run_session(self.flight.names, ba_enabled=True, backlog_policy="all")
        drawn, _, along, across = self.quality(state)
        self.assertEqual(len(drawn), len(self.flight.names))
        self.assertEqual({r["status"] for r in state.records.values()}, {"ba_window"})
        self.assertEqual(state.runtime["ground_src"], "ba_chain")
        self.assertLess(np.median(along), 1.0)
        self.assertLess(np.median(across), 1.0)
        self.assertTrue(all(r.get("ba", {}).get("ok") for n, r in state.records.items()
                            if n != self.flight.names[0]))
        self.assertTrue(all(r["timing_ms"]["ba"] >= 0 for n, r in state.records.items()
                            if n != self.flight.names[0]))
        # The early strip and the current window retain their own accepted
        # planes, rather than silently drawing every tile at the final plane.
        self.assertGreater(len({round(r["ground_alt_enu"], 6) for r in drawn.values()}), 1)
        for record in drawn.values():
            self.assertAlmostEqual(record["agl_m"], record["pose"]["C"][2] - record["ground_alt_enu"])
            seam = record.get("seam")
            if seam:
                self.assertAlmostEqual(seam["ground_new"], record["ground_alt_enu"])
                self.assertAlmostEqual(seam["ground_ref"], drawn[Path(seam["ref"]).stem]["ground_alt_enu"])
        first = [h for h in state.history if h["id"] == self.flight.names[0]]
        self.assertEqual(first[0]["status"], "waiting_scale")
        self.assertNotIn("png", first[0])
        replaced = 0
        for name in self.flight.names:
            changes = [h for h in state.history if h["id"] == name and h.get("png")]
            png_revs = {}
            for row in changes:
                png_revs.setdefault(row["png"], row["rev"])
            if len(png_revs) > 1:
                replaced += 1
                revs = list(png_revs.values())
                self.assertEqual(revs, sorted(set(revs)))
        self.assertGreaterEqual(replaced, 2)

    def test_ba_resume_rebuilds_engine_and_continues_adjusting(self):
        before = self.run_session(self.flight.names[:6], ba_enabled=True, backlog_policy="all")
        old_adjusted = {name + ".JPG" for name, r in before.records.items() if r["status"] == "ba_window"}
        self.assertTrue(old_adjusted)
        track_files = list((self.root / "work/t/tracks").glob("*.npz"))
        self.assertGreaterEqual(len(track_files), 5)
        after = self.run_session(self.flight.names[6:], resume=True, ba_enabled=True, backlog_policy="all")
        engine = FakeSession.last.engine
        self.assertEqual(set(engine.frames), {n + ".JPG" for n in self.flight.names})
        self.assertTrue(all(engine.frames[name]["adjusted"] for name in old_adjusted))
        self.assertTrue(engine.store.connected(self.flight.names[2] + ".JPG"))
        self.assertTrue(all(after.records[n]["status"] == "ba_window" for n in self.flight.names[6:]))
        _, _, along, across = self.quality(after)
        self.assertLess(np.median(along), 1.0)
        self.assertLess(np.median(across), 1.0)

    def test_ba_keeps_fixed_ground_for_every_tile(self):
        state = self.run_session(self.flight.names[:6], ground_alt=13.0, ba_enabled=True, backlog_policy="all")
        self.assertEqual(state.runtime["ground_src"], "argument_enu")
        self.assertTrue(all(r["ground_src"] == "argument_enu" for r in state.records.values()))
        self.assertEqual({r["ground_alt_enu"] for r in state.records.values()}, {13.0})
        self.assertEqual({r["status"] for r in state.records.values()}, {"ba_window"})

    def test_resume_processes_more_pending_frames_than_the_window(self):
        first = self.run_session(self.flight.names[:7], ba_enabled=True, backlog_policy="all", ba_window=3)
        pending = self.flight.names[3:7]
        # Recreate a checkpoint with four ingested, never-oriented frames and a
        # three-frame window. The copied images are already durable, as after a
        # process exit between ingestion and orientation.
        records = copy.deepcopy(first.records)
        for name in pending:
            record = copy.deepcopy(next(r for r in first.history if r["id"] == name and r["rev"] == 0))
            for key in ("png", "kml", "rect", "quad", "tile_size", "pose", "delta", "ground_alt_enu",
                        "ground_src", "ground_settled", "agl_m", "seam", "ba"):
                record.pop(key, None)
            record.update(complete=False, status="waiting_scale", timing_ms={})
            records[name] = record
            FakeSession.features.discard(name + ".JPG")
            (self.root / "work/t/tracks" / (name + ".npz")).unlink(missing_ok=True)
        first.file.write_text(json.dumps(records), encoding="utf-8")
        solve, current = window_ba.BaEngine.solve, []

        def observe(engine, *args, **kwargs):
            current.append(engine.order[-1])
            return solve(engine, *args, **kwargs)

        with mock.patch.object(window_ba.BaEngine, "solve", observe):
            state = self.run_session([], resume=True, ba_enabled=True, backlog_policy="all", ba_window=3)
        self.assertEqual(current, [name + ".JPG" for name in pending])
        self.assertTrue(all(state.records[name]["status"] == "ba_window" for name in pending))
        self.assertTrue(all(state.records[name]["complete"] for name in pending))

    def test_behind_pending_frames_wait_for_orientation_before_drawing(self):
        state = self.run_session(self.flight.names[:6], late=8.0, ba_enabled=True)
        pending = [r for r in state.history if not r.get("complete", True)]
        self.assertEqual({r["id"] for r in pending}, set(self.flight.names[:6]))
        self.assertTrue(all(not r.get("png") for r in pending))
        self.assertTrue(all(r["complete"] and r.get("png") for r in state.records.values()))

    def test_fresh_arrivals_defer_display_while_an_old_geometry_job_waits(self):
        names = self.flight.names[:4]

        def burst(watcher):
            events, Watcher.feed = Watcher.feed, []
            if events:
                now = time.time()
                events[0].arrival_time = now - 8.0
                for event in events[1:]:
                    event.arrival_time = now
            return events

        # All four files reach the incoming queue together. Ingestion takes
        # precedence, so the first orientation job remains eight seconds old
        # while the three fresh priors are published. Known ground would permit
        # drawing them if only each new event's own age were checked.
        with mock.patch.object(Watcher, "scan", burst):
            state = self.run_session(names, ground_alt=13.0)
        priors = {r["id"]: r for r in state.history if r["rev"] == 0}
        self.assertEqual(set(priors), set(names))
        self.assertGreater(priors[names[0]]["prior_latency_s"], Config.max_lag_s)
        self.assertTrue(all(priors[name]["prior_latency_s"] < Config.max_lag_s for name in names[1:]))
        fresh_pending = [r for r in state.history if r["id"] in names[1:] and not r.get("complete", True)]
        self.assertEqual({r["id"] for r in fresh_pending}, set(names[1:]))
        self.assertTrue(all(not r.get("png") for r in fresh_pending))
        self.assertTrue(all(r["complete"] and r.get("png") for r in state.records.values()))

    def test_accepted_ba_draw_failure_retries_with_its_matching_pose_and_ground(self):
        name = self.flight.names[1]
        failed = []

        def write_once_failure(path, image):
            path = Path(path)
            if path.name == name + "_r1.png" and not failed:
                failed.append(str(path))
                raise OSError("injected BA draw failure")
            path.write_bytes(b"png")

        state = self.run_session(self.flight.names[:4], assumed_agl=100.0, ba_enabled=True,
                                 backlog_policy="all", png_writer=write_once_failure)
        self.assertEqual(len(failed), 1)
        history = [r for r in state.history if r["id"] == name]
        before = next(r for r in history if r["rev"] == 0)
        failure = next(r for r in history if "injected BA draw failure" in r["msg"])
        for key in ("png", "pose", "ground_alt_enu"):
            self.assertEqual(failure[key], before[key])
        self.assertTrue(failure["ba"]["ok"])
        final = state.records[name]
        self.assertEqual(final["status"], "ba_window")
        self.assertNotEqual(final["png"], before["png"])
        self.assertGreater(final["rev"], failure["rev"])
        self.assertAlmostEqual(final["ground_alt_enu"], self.flight.ground, delta=5.0)
        self.assertGreater(abs(final["ground_alt_enu"] - before["ground_alt_enu"]), 10.0)
        self.assertAlmostEqual(final["agl_m"], final["pose"]["C"][2] - final["ground_alt_enu"])
        self.assertGreater(rotation_angle(np.asarray(final["pose"]["R_wc"]) @ np.asarray(before["pose"]["R_wc"]).T), 1.0)
        _, _, along, _ = self.quality(state)
        self.assertLess(np.median(along), 1.0)

    def accepted_ba_for_io_test(self, engine, *args, **kwargs):
        """A coherent accepted result, so I/O tests do not depend on numerical convergence."""
        if len(engine.order) < 2:
            return dict(ok=False, reason="no_ground", ground=None, ground_pairs=0, changed={})
        changed = {}
        for name in engine.order:
            index = self.flight.names.index(Path(name).stem)
            R, C, ground = self.flight.R[index].copy(), self.flight.C[index].copy(), self.flight.ground
            engine.frames[name].update(R=R, C=C, ground=ground, adjusted=True)
            changed[name] = (R, C, ground)
        return dict(ok=True, reason="", ground=self.flight.ground, ground_pairs=len(engine.order) - 1,
                    changed=changed, rms_px=0.2, median_px=0.15, inlier_ratio=0.9, n_obs=240,
                    n_points=120, n_cameras=len(engine.order), n_free=len(engine.order), iterations=1,
                    gps_shift_m=0.5)

    def test_accepted_ba_session_replace_retries_a_transient_lock(self):
        replace = live_mosaic.os.replace
        attempts = []

        def locked_once(source, destination):
            if Path(destination).name == "session.json":
                payload = json.loads(Path(source).read_text(encoding="utf-8"))
                if payload.get("ground_src") == "ba_chain":
                    attempts.append(FakeSession.last.engine.order[-1])
                    if len(attempts) == 1:
                        raise PermissionError("injected transient session lock")
            return replace(source, destination)

        with mock.patch.object(window_ba.BaEngine, "solve", autospec=True, side_effect=self.accepted_ba_for_io_test), \
                mock.patch.object(live_mosaic.os, "replace", locked_once):
            state = self.run_session(self.flight.names[:2], ba_enabled=True, backlog_policy="all")
        self.assertEqual(attempts, [self.flight.names[1] + ".JPG"] * 2)
        saved = json.loads((self.root / "work/t/session.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["ground_src"], "ba_chain")
        self.assertEqual(saved["ground_alt_enu"], self.flight.ground)
        current = state.records[self.flight.names[1]]
        self.assertEqual(current["status"], "ba_window")
        self.assertIn("seam", current)
        self.assertNotIn("平差会话保存失败", current["msg"])

    def test_accepted_ba_session_lock_keeps_coherent_tiles_and_seams(self):
        replace = live_mosaic.os.replace
        failures = []

        def session_locked(source, destination):
            if Path(destination).name == "session.json":
                payload = json.loads(Path(source).read_text(encoding="utf-8"))
                if payload.get("ground_src") == "ba_chain":
                    failures.append(FakeSession.last.engine.order[-1])
                    raise PermissionError("injected persistent BA session lock")
            return replace(source, destination)

        with mock.patch.object(window_ba.BaEngine, "solve", autospec=True, side_effect=self.accepted_ba_for_io_test), \
                mock.patch.object(live_mosaic.os, "replace", session_locked), \
                self.assertLogs(live_mosaic.LOG, level="WARNING") as logs:
            state = self.run_session(self.flight.names[:3], ba_enabled=True, backlog_policy="all")
        self.assertGreater(len(failures), 2)
        self.assertTrue(any("injected persistent BA session lock" in line for line in logs.output))
        self.assertEqual(state.runtime["ground_src"], "ba_chain")
        self.assertEqual(state.runtime["ground_alt_enu"], self.flight.ground)
        saved = json.loads((self.root / "work/t/session.json").read_text(encoding="utf-8"))
        self.assertNotEqual(saved.get("ground_src"), "ba_chain")  # The checkpoint really did fail.
        for name, record in state.records.items():
            frame = FakeSession.last.engine.frames[name + ".JPG"]
            self.assertEqual(record["status"], "ba_window")
            self.assertTrue(record["complete"] and record.get("png"))
            np.testing.assert_array_equal(record["pose"]["R_wc"], frame["R"])
            np.testing.assert_array_equal(record["pose"]["C"], frame["C"])
            self.assertEqual(record["ground_alt_enu"], frame["ground"])
            self.assertAlmostEqual(record["agl_m"], frame["C"][2] - frame["ground"])
        for name in self.flight.names[1:3]:
            record = state.records[name]
            self.assertTrue(record["ba"]["ok"])
            self.assertEqual(record["ba"]["n_obs"], 240)
            self.assertEqual(record["ba"]["median_px"], 0.15)
            self.assertEqual(record["ba"]["inlier_ratio"], 0.9)
            self.assertIn("平差会话保存失败", record["msg"])
            self.assertIn("injected persistent BA session lock", record["msg"])
            self.assertIn("seam", record)
            self.assertTrue((self.root / "work/t/pairs" / (name + ".npz")).is_file())
        _, _, along, _ = self.quality(state)
        self.assertLess(np.median(along), 1.0)

    def test_non_ba_session_checkpoint_failure_keeps_the_error_path(self):
        replace = live_mosaic.os.replace

        def session_locked(source, destination):
            if Path(destination).name == "session.json":
                raise PermissionError("injected non-BA session lock")
            return replace(source, destination)

        with mock.patch.object(live_mosaic.os, "replace", session_locked), \
                self.assertLogs(live_mosaic.LOG, level="ERROR"):
            state = self.run_session(self.flight.names[:1], ground_alt=13.0, ba_enabled=False)
        record = state.records[self.flight.names[0]]
        self.assertEqual(record["status"], "skipped:error")
        self.assertIn("injected non-BA session lock", record["msg"])
        self.assertNotIn("png", record)
        self.assertTrue(record["complete"])

    def test_ba_rejection_preserves_previously_published_tiles(self):
        first = self.run_session(self.flight.names[:6], ba_enabled=True, backlog_policy="all")
        saved = {n: {key: copy.deepcopy(r[key]) for key in ("png", "pose", "ground_alt_enu")}
                 for n, r in first.records.items()}
        rejection = dict(ok=False, reason="reprojection", ground=None, ground_pairs=0, changed={})
        with mock.patch.object(window_ba.BaEngine, "solve", return_value=rejection):
            after = self.run_session(self.flight.names[6:7], resume=True, ba_enabled=True, backlog_policy="all")
        for name, published in saved.items():
            self.assertEqual({key: after.records[name][key] for key in published}, published)
            self.assertEqual(after.records[name]["status"], "ba_window")
        current = after.records[self.flight.names[6]]
        self.assertNotEqual(current["status"], "ba_window")
        self.assertFalse(current["ba"]["ok"])
        self.assertIn("reprojection", current["msg"])
        self.assertTrue(current["complete"])

    def test_fallback_reference_attitude_reaches_the_next_ba_solve(self):
        observed = []

        def reject_without_solving(engine, *args, **kwargs):
            if len(engine.order) == 3:
                ref = engine.order[0]
                published = State.last.records[Path(ref).stem]
                observed.append(dict(engine=engine.frames[ref]["R"].copy(),
                                     published=np.asarray(published["pose"]["R_wc"]),
                                     prior=np.asarray(published["pose_prior"]["R_wc"]),
                                     status=published["status"], adjusted=engine.frames[ref]["adjusted"]))
            return dict(ok=False, reason="reprojection", ground=None, ground_pairs=0, changed={})

        # The second frame falls back to pair geometry and improves the first
        # frame's attitude. Inspect the third BA call without running its solver.
        with mock.patch.object(window_ba.BaEngine, "solve", reject_without_solving):
            self.run_session(self.flight.names[:3], ba_enabled=True, backlog_policy="all")
        self.assertEqual(len(observed), 1)
        snapshot = observed[0]
        self.assertEqual(snapshot["status"], "pair_aligned_ref")
        self.assertFalse(snapshot["adjusted"])
        self.assertGreater(rotation_angle(snapshot["published"] @ snapshot["prior"].T), 1.0)
        np.testing.assert_array_equal(snapshot["engine"], snapshot["published"])

    def test_ba_resume_tolerates_missing_and_corrupt_tracks(self):
        self.run_session(self.flight.names[:6], ba_enabled=True, backlog_policy="all")
        tracks = self.root / "work/t/tracks"
        (tracks / (self.flight.names[2] + ".npz")).unlink()
        (tracks / (self.flight.names[3] + ".npz")).write_bytes(b"not an npz archive")
        state = self.run_session(self.flight.names[6:7], resume=True, ba_enabled=True, backlog_policy="all")
        self.assertEqual(len(state.records), 7)
        self.assertEqual(state.records[self.flight.names[6]]["status"], "ba_window")
        self.assertTrue(state.records[self.flight.names[6]]["complete"])
        self.assertEqual(len(FakeSession.last.engine.frames), 7)

    def test_opk_default_path_does_not_create_ba_engine(self):
        FakeSession.attitude_metadata = True
        with mock.patch.object(FakeSession, "ba_engine", side_effect=AssertionError("OPK must keep the existing path")) as engine:
            state = self.run_session(self.flight.names[:4], ba_enabled=True, backlog_policy="all")
        engine.assert_not_called()
        self.assertNotIn("ba_window", {r["status"] for r in state.records.values()})
        self.assertTrue(all(r["pose_prior"]["src"] == "opk" for r in state.records.values()))
        self.assertTrue(all(r["complete"] for r in state.records.values()))

    def test_weak_current_frame_is_not_mislabeled_when_old_window_solves(self):
        FakeSession.weak_names = {self.flight.names[4]}
        state = self.run_session(self.flight.names[:5], ba_enabled=True, backlog_policy="all")
        self.assertTrue(any(r["status"] == "ba_window" for n, r in state.records.items()
                            if n != self.flight.names[4]))
        current = state.records[self.flight.names[4]]
        self.assertNotEqual(current["status"], "ba_window")
        self.assertTrue(current["complete"])
        self.assertTrue(current["ba"]["ok"])
        self.assertFalse(current["ba"]["current_adjusted"])
        engine = FakeSession.last.engine
        self.assertFalse(engine.frames[self.flight.names[4] + ".JPG"]["adjusted"])


if __name__ == "__main__":
    unittest.main()
