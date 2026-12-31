"""Run the plane-constrained window adjustment on a FINISHED session, without OpenSfM and without images.

Input: output/live/<session>/manifest.json and work/<session>/pairs/*.npz (the inlier bearings the live
worker cached for every oriented frame). Output: seam statistics of the published tiles and of the
adjusted poses on the same matches, the ground height from the strip statistics, and optionally the
radial distortion. Exit code 0 = the gate below is met, 1 = not met, 2 = input error.

    python tools\\ba_offline.py --session scale_fix674_20261113 --output docs\\ba_offline_674.json
    python tools\\ba_offline.py --session scale_fix674_20261113 --calibrate
"""
import argparse
import collections
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from realtime import window_ba as wb

GATE = dict(seam_median_m=1.5, seam_p90_m=3.0, adjusted_fraction=0.8)


def dist(values):
    values = np.asarray([v for v in values if v is not None and np.isfinite(v)], dtype=float)
    if not len(values):
        return dict(n=0)
    return dict(n=int(len(values)), median=float(np.median(values)), p90=float(np.percentile(values, 90)),
                max=float(values.max()))


def hits(R, C, ground, bearings):
    d = bearings @ R
    ok = d[:, 2] < -1e-6
    return C[:2] + d[:, :2] * ((C[2] - ground) / np.where(ok, -d[:, 2], 1.0))[:, None], ok


def seam(pose_a, ground_a, pose_b, ground_b, b_ref, b_new):
    g1, ok1 = hits(pose_a[0], pose_a[1], ground_a, b_ref)
    g2, ok2 = hits(pose_b[0], pose_b[1], ground_b, b_new)
    err = np.linalg.norm(g1 - g2, axis=1)[ok1 & ok2]
    return float(np.median(err)) if len(err) else None


def focal_from_session(work):
    cameras = json.loads((work / "opensfm/camera_models.json").read_text(encoding="utf-8"))
    exif = next(iter(sorted((work / "opensfm/exif").glob("*.exif"))))
    meta = json.loads(exif.read_text(encoding="utf-8"))
    camera = cameras[meta["camera"]]
    return float(camera.get("focal_x", camera.get("focal"))) * max(int(meta["width"]), int(meta["height"]))


def run(session, root=ROOT, focal_px=None, k1=0.0, calibrate=False, strip_gap_s=20.0, limit=0):
    directory, work = Path(root) / "output/live" / session, Path(root) / "work" / session
    items = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))["items"]
    items = sorted((i for i in items if i.get("pose_prior")), key=lambda i: i.get("capture_time", 0))
    if limit:
        items = items[:limit]
    focal_px = focal_px or focal_from_session(work)
    engine = wb.BaEngine(focal_px, engine=dict(k1=k1))
    by_name = {item["id"] + ".JPG": item for item in items}
    published, pairs, results, seconds = {}, [], [], []
    previous = None
    for item in items:
        name = item["id"] + ".JPG"
        pose = item.get("pose") or item["pose_prior"]
        R, C = np.asarray(pose["R_wc"], dtype=float), np.asarray(pose["C"], dtype=float)
        if item.get("png") and item.get("ground_alt_enu") is not None:
            published[name] = ((R, C), float(item["ground_alt_enu"]))
        engine.add_frame(name, np.asarray(item["pose_prior"]["C"], dtype=float), R)
        path = work / "pairs" / (item["id"] + ".npz")
        if path.is_file():
            with np.load(path, allow_pickle=False) as data:
                ref, b_ref, b_new = str(data["ref"].item()), np.asarray(data["b_ref"], float), np.asarray(data["b_new"], float)
            if ref in by_name and ref in engine.frames and len(b_ref) >= 8:
                xy_ref, xy_new = b_ref[:, :2] / b_ref[:, 2:3], b_new[:, :2] / b_new[:, 2:3]
                # the same feature has the same bearing in every pair it appears in: that is its identity here
                keys_ref = [tuple(v) for v in np.round(xy_ref, 9).tolist()]
                keys_new = [tuple(v) for v in np.round(xy_new, 9).tolist()]
                gap = abs(item.get("capture_time", 0) - by_name[ref].get("capture_time", 0))
                engine.add_pair(ref, name, keys_ref, xy_ref, keys_new, xy_new, chain=(ref == previous and gap <= strip_gap_s))
                pairs.append((ref, name, b_ref, b_new))
                start = time.perf_counter()
                results.append(engine.solve())
                seconds.append(time.perf_counter() - start)
        previous = name
    adjusted = {n: ((f["R"], f["C"]), f["ground"]) for n, f in engine.frames.items() if f["adjusted"]}
    before = [seam(published[a][0], published[a][1], published[b][0], published[b][1], x, y)
              for a, b, x, y in pairs if a in published and b in published]
    after = [seam(adjusted[a][0], adjusted[a][1], adjusted[b][0], adjusted[b][1], x, y)
             for a, b, x, y in pairs if a in adjusted and b in adjusted]
    ground, n_ground = engine.ground()
    shifts = [float(np.linalg.norm(f["C"][:2] - f["gps"][:2])) for f in engine.frames.values() if f["adjusted"]]
    summary = dict(
        session=session, frames=len(items), pairs=len(pairs), focal_px=focal_px, k1=k1,
        seam_published_m=dist(before), seam_adjusted_m=dist(after),
        adjusted_frames=len(adjusted), adjusted_pair_fraction=len(after) / max(len(pairs), 1),
        solves=dict(total=len(results), ok=sum(r["ok"] for r in results),
                    rejected=dict(collections.Counter(r["reason"] for r in results if not r["ok"]))),
        rms_px=dist(r.get("rms_px") for r in results if r["ok"]),
        ground=dict(height_enu=ground, pairs_used=n_ground,
                    single_pair_heights=dist(z - b / p for b, p, z in engine.samples)),
        agl_m=dist(f["gps"][2] - f["ground"] for f in engine.frames.values() if f["adjusted"]),
        mount_tilt_deg=np.degrees(engine.mount).round(2).tolist(), gps_shift_m=dist(shifts),
        solve_ms=dist(1000 * s for s in seconds))
    targets = {}
    for name in ("X_006_00048.JPG", "X_006_00049.JPG"):
        if name in adjusted:
            targets[name] = dict(agl_m=float(engine.frames[name]["gps"][2] - adjusted[name][1]), ground_enu=adjusted[name][1])
    summary["targets"] = targets
    if calibrate:
        summary["calibration"] = engine.calibrate(list(adjusted)[-60:])
    after_stats = summary["seam_adjusted_m"]
    summary["gate"] = dict(thresholds=GATE, passed=bool(
        after_stats.get("n", 0) > 0 and after_stats["median"] <= GATE["seam_median_m"]
        and after_stats["p90"] <= GATE["seam_p90_m"] and summary["adjusted_pair_fraction"] >= GATE["adjusted_fraction"]))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", required=True)
    parser.add_argument("--focal-px", type=float, help="default: from work/<session>/opensfm")
    parser.add_argument("--k1", type=float, default=0.0, help="radial distortion to assume")
    parser.add_argument("--calibrate", action="store_true", help="also estimate k1 from the last 60 adjusted frames")
    parser.add_argument("--limit", type=int, default=0, help="only the first N frames")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        summary = run(args.session, focal_px=args.focal_px, k1=args.k1, calibrate=args.calibrate, limit=args.limit)
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        print(json.dumps(dict(session=args.session, error=str(exc)), ensure_ascii=False))
        return 2
    payload = json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if summary["gate"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
