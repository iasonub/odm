r"""Small, repeatable native-thread comparison; run only after live replay stops.

ODM environment, two fresh processes:
  python work\ba_native_benchmark.py --openblas-threads default --output work\ba_native_default.json
  python work\ba_native_benchmark.py --openblas-threads 1 --output work\ba_native_1.json

No OpenSfM calls, extraction, matching, full replay, calibration, or changed gates.
The default target is an accepted 8-camera, 3388-point window in ba674_20261114.
Only 2 or 3 BA calls are permitted per invocation. Warp trials alternate the
original OpenCV thread count and one thread on the same decoded image/footprint.

Historical pre-solve poses/mount were not persisted. This reconstructs the real
cached observation set, verifies its camera/point counts against that accepted
record, and fixes the final published poses and a documented mount estimate as
inputs. It is a controlled thread-setting comparison, not an exact replay of
the historical solve, its convergence path, or its original wall time.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def json_file(path):
    result = json.loads(Path(path).read_text(encoding="utf-8"))
    json.dumps(result, allow_nan=False)
    return result


def array_hash(np, arrays, decimals=None):
    digest = hashlib.sha256()
    for name, value in arrays:
        array = np.asarray(value)
        if decimals is not None and array.dtype.kind == "f":
            array = np.round(array, decimals)
            array = np.where(array == 0, 0.0, array)
        array = np.ascontiguousarray(array)
        digest.update(name.encode("utf-8"))
        digest.update(str(array.dtype).encode("ascii"))
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.tobytes())
    return digest.hexdigest()


def finite_or_none(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return value


def reconstruct(np, wb, session, target_id):
    from realtime.state import load_manifest

    work = ROOT / "work" / session
    manifest = load_manifest(ROOT / "output" / "live" / session)
    session_data = json_file(work / "session.json")
    config = session_data["config"]
    rows = sorted((row for row in manifest["items"] if row.get("pose_prior")),
                  key=lambda row: (row.get("arrival_time", row.get("capture_time", 0)), row["id"]))
    target_index = next(i for i, row in enumerate(rows) if row["id"] == target_id)
    target = rows[target_index]
    diagnostic = target.get("ba", {})
    if diagnostic.get("ok") is not True or diagnostic.get("current_adjusted") is not True:
        raise ValueError("target must have an accepted current-frame BA record")
    if diagnostic.get("n_cameras") != diagnostic.get("n_free"):
        raise ValueError("select an accepted window with no fixed anchors for this small comparison")
    prefix = rows[:target_index + 1]
    cameras = json_file(work / "opensfm" / "camera_models.json")
    metadata = {row["id"] + ".JPG": json_file(work / "opensfm" / "exif" / (row["id"] + ".JPG.exif"))
                for row in prefix}
    camera_id = metadata[target_id + ".JPG"]["camera"]
    prefix = [row for row in prefix if metadata[row["id"] + ".JPG"]["camera"] == camera_id]
    names_before_target = {row["id"] + ".JPG" for row in prefix}
    by_name = {row["id"] + ".JPG": row for row in prefix}
    store = wb.TrackStore()
    cache_info = []
    for row in prefix:
        name = row["id"] + ".JPG"
        path = work / "tracks" / (row["id"] + ".npz")
        if not path.is_file():
            continue
        cache_info.append(dict(file=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        with np.load(path, allow_pickle=False) as data:
            if int(data["version"].item()) != 1:
                raise ValueError("unsupported tracks version: " + str(path))
            for index in range(int(data["count"].item())):
                key = str(index) + "_"
                ref = str(data[key + "ref"].item())
                if ref not in names_before_target:
                    continue
                ids_a, ids_b = np.asarray(data[key + "i_ref"]), np.asarray(data[key + "i_new"])
                a, b = np.asarray(data[key + "xy_ref"], float), np.asarray(data[key + "xy_new"], float)
                if (ids_a.ndim != 1 or ids_b.shape != ids_a.shape or a.shape != (len(ids_a), 2)
                        or b.shape != a.shape or not np.isfinite(a).all() or not np.isfinite(b).all()):
                    raise ValueError("invalid cached observations: " + str(path))
                store.add_pair(ref, ids_a, a, name, ids_b, b)
    cfg = dict(wb.DEFAULTS)
    for source, destination in (
        ("ba_sigma_px", "sigma_px"), ("ba_sigma_gps_xy_m", "sigma_gps_xy"),
        ("ba_sigma_gps_z_m", "sigma_gps_z"), ("ba_sigma_tilt_deg", "sigma_tilt_deg"),
        ("ba_max_rms_px", "max_rms_px"), ("min_agl_m", "min_agl_m"), ("max_agl_m", "max_agl_m"),
    ):
        cfg[destination] = config[source]
    active = [row["id"] + ".JPG" for row in prefix[-int(config["ba_window"]):]]
    cam, pt, xy = store.window(active)
    while True:
        counts = np.bincount(cam, minlength=len(active))
        weak = {name for index, name in enumerate(active) if counts[index] < cfg["min_obs_per_camera"]}
        if not weak:
            break
        active = [name for name in active if name not in weak]
        if len(active) < 2:
            raise ValueError("cached window has fewer than two usable cameras")
        cam, pt, xy = store.window(active)
    point_count = int(pt.max()) + 1 if len(pt) else 0
    if len(active) != diagnostic["n_cameras"] or point_count != diagnostic["n_points"]:
        raise ValueError("reconstructed size differs from historical record: cameras=%s/%s points=%s/%s; "
                         "do not claim an exact observation-window comparison"
                         % (len(active), diagnostic["n_cameras"], point_count, diagnostic["n_points"]))
    R = np.asarray([by_name[name]["pose"]["R_wc"] for name in active], dtype=float)
    C = np.asarray([by_name[name]["pose"]["C"] for name in active], dtype=float)
    gps = np.asarray([by_name[name]["pose_prior"]["C"] for name in active], dtype=float)
    free = np.ones(len(active), dtype=bool)
    ground = float(diagnostic["ground"])
    # Fixed, reproducible mount estimate. The historical accepted-solve mount
    # history was not stored, so this is explicitly not its reconstruction.
    mount = np.median((-R[:, :, 2])[:, :2], axis=0)

    def gps_sigma(name, keys, default):
        gps_metadata = metadata[name].get("gps", {})
        values = [float(gps_metadata[key]) for key in keys
                  if isinstance(gps_metadata.get(key), (int, float))
                  and math.isfinite(gps_metadata[key]) and gps_metadata[key] > 0]
        return max(values) if values else default

    sigma_xy = np.asarray([gps_sigma(name, ("latitude_std", "longitude_std"), cfg["sigma_gps_xy"])
                           for name in active])
    sigma_z = np.asarray([gps_sigma(name, ("altitude_std",), cfg["sigma_gps_z"]) for name in active])
    model = cameras[camera_id]
    meta = metadata[target_id + ".JPG"]
    focal = float(model.get("focal_x", model.get("focal"))) * max(int(meta["width"]), int(meta["height"]))
    k1 = float(config["ba_k1"])
    arrays = dict(R=R, C=C, free=free, gps=gps, cam=cam, pt=pt, xy=xy,
                  sigma_xy=sigma_xy, sigma_z=sigma_z, mount=mount)
    input_hash = hashlib.sha256()
    input_hash.update(array_hash(np, sorted(arrays.items())).encode("ascii"))
    input_hash.update(json.dumps(dict(cfg=cfg, focal_px=focal, ground=ground, k1=k1),
                                 sort_keys=True, allow_nan=False).encode("utf-8"))
    description = dict(
        names=active, n_cameras=len(active), n_free=int(free.sum()), n_points=point_count, n_obs=len(cam),
        observations_per_camera=np.bincount(cam, minlength=len(active)).tolist(),
        historical_ba_record=diagnostic, historical_timing_ms_ba=target.get("timing_ms", {}).get("ba"),
        observation_size_matches_record=True, historical_initial_conditions_recovered=False,
        initial_pose_source="latest published manifest poses", mount_source="median down-vector XY of those fixed initial poses",
        ground=ground, mount=mount.tolist(), focal_px=focal, k1=k1, cfg=cfg,
        input_sha256=input_hash.hexdigest(), tracks_cache=cache_info,
        observations_sha256=array_hash(np, [(key, arrays[key]) for key in ("cam", "pt", "xy")]),
    )
    return arrays, cfg, focal, ground, k1, description, target, config, work


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", default="ba674_20261114")
    parser.add_argument("--target", default="X_006_00012")
    parser.add_argument("--repeats", type=int, choices=(2, 3), default=3)
    parser.add_argument("--openblas-threads", choices=("inherit", "default", "1"), default="inherit")
    parser.add_argument("--output", type=Path, default=ROOT / "work" / "ba_native_benchmark.json")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.session) or not re.fullmatch(r"[A-Za-z0-9_-]+", args.target):
        parser.error("session and target must contain only ASCII letters, digits, underscores or hyphens")
    # All native-library imports occur AFTER environment selection in this fresh
    # process. Runtime switching of already-imported OpenBLAS is not used.
    if args.openblas_threads == "1":
        os.environ["OPENBLAS_NUM_THREADS"] = "1"
    elif args.openblas_threads == "default":
        os.environ.pop("OPENBLAS_NUM_THREADS", None)
    import numpy as np
    import cv2
    from realtime import window_ba as wb
    from realtime.footprint import read_image, warp_to_geographic

    try:
        from threadpoolctl import threadpool_info
        pools_before = threadpool_info()
    except ImportError:
        threadpool_info = None
        pools_before = {"unavailable": "threadpoolctl is not installed; no package was installed"}
    original_cv_threads = cv2.getNumThreads()
    arrays, cfg, focal, ground, k1, description, target, config, work = reconstruct(np, wb, args.session, args.target)
    trials = []
    first_result = None
    for trial in range(args.repeats):
        fixed = {key: value.copy() for key, value in arrays.items()}
        started = time.perf_counter()
        result = wb.solve_window(fixed["R"], fixed["C"], fixed["free"], fixed["gps"],
                                 fixed["cam"], fixed["pt"], fixed["xy"], focal, ground, cfg=cfg,
                                 sigma_xy=fixed["sigma_xy"], sigma_z=fixed["sigma_z"], mount=fixed["mount"], k1=k1)
        elapsed_ms = (time.perf_counter() - started) * 1000
        if first_result is None:
            first_result = result
        has_poses = "R" in result and "C" in result
        trials.append(dict(
            trial=trial + 1, solve_ms=elapsed_ms, accepted=bool(result["ok"]), reason=result["reason"],
            rms_px=finite_or_none(result.get("rms_px")), iterations=result.get("iterations"),
            n_points=result.get("n_points"), n_obs=result.get("n_obs"),
            poses_sha256=array_hash(np, [(key, result[key]) for key in ("R", "C")]) if has_poses else None,
            poses_rounded_9_sha256=array_hash(np, [(key, result[key]) for key in ("R", "C")], 9) if has_poses else None,
            max_abs_C_difference_from_trial1=float(np.max(np.abs(result["C"] - first_result["C"]))) if has_poses else None,
            max_abs_R_difference_from_trial1=float(np.max(np.abs(result["R"] - first_result["R"]))) if has_poses else None,
        ))
    # Decode once, outside timings. The published quad is exactly the same
    # footprint for every trial. No footprint recomputation or image output.
    image_path = work / "images" / (args.target + ".JPG")
    image = read_image(image_path)
    if len(target.get("quad", [])) != 4:
        raise ValueError("target must have a published quad")
    ll = {key: (point[1], point[0]) for key, point in zip(("ll", "lr", "ur", "ul"), target["quad"])}
    warp_trials = []
    try:
        for trial in range(args.repeats):
            modes = [("original", original_cv_threads), ("one", 1)]
            if trial % 2:
                modes.reverse()
            for label, threads in modes:
                cv2.setNumThreads(threads)
                started = time.perf_counter()
                out, rectangle, size = warp_to_geographic(image, ll, int(config["overlay_max_side"]))
                elapsed_ms = (time.perf_counter() - started) * 1000
                warp_trials.append(dict(trial=trial + 1, mode=label, requested_threads=threads,
                                        reported_threads=cv2.getNumThreads(), warp_ms=elapsed_ms,
                                        shape=list(out.shape), rectangle=rectangle, size=size,
                                        output_sha256=array_hash(np, [("rgba", out)])))
    finally:
        cv2.setNumThreads(original_cv_threads)
    result = dict(
        session=args.session, target=args.target, repeats=args.repeats,
        limitations=[
            "This process performs only the listed small BA and warp trials. No live/session/reference file is modified.",
            "Historical pre-solve poses, mount history, and process scheduling were not persisted; the historical wall time is context, not a reproduced baseline.",
            "Only thread settings differ between fresh-process runs when input_sha256 matches. Compare accepted/reason/RMS/pose hashes as well as timings.",
            "The first BA trial includes cold library/cache effects; every trial is retained, and the median of later trials is reported separately.",
            "Warp timings exclude decode, PNG encoding, disk I/O, and KML; they are not directly comparable to the worker's complete timing_ms.warp field.",
            "Small sample timings are evidence for this fixed window and host state, not proof of the full replay's slowdown cause.",
            "MAX_THREADS in NumPy build metadata is a compile-time limit; threadpool_info reports the runtime pool configuration.",
        ],
        runtime=dict(python=sys.executable, numpy=np.__version__, opencv=cv2.__version__,
                     logical_cpu_count=os.cpu_count(), requested_openblas_threads=args.openblas_threads,
                     environment={key: os.environ.get(key) for key in
                                  ("OPENBLAS_NUM_THREADS", "OPENBLAS_DEFAULT_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")},
                     numpy_build=np.__config__.show(mode="dicts"),
                     opencv_original_threads=original_cv_threads,
                     opencv_build_parallel_lines=[line.strip() for line in cv2.getBuildInformation().splitlines()
                                                   if "Parallel framework" in line or "Intel IPP" in line],
                     threadpools_before=pools_before,
                     threadpools_after=threadpool_info() if threadpool_info is not None else None),
        input=description,
        ba=dict(trials=trials, median_ms=statistics.median(trial["solve_ms"] for trial in trials),
                later_trials_median_ms=statistics.median(trial["solve_ms"] for trial in trials[1:]),
                first_trial_poses={key: first_result[key].tolist() for key in ("R", "C") if key in first_result}),
        warp=dict(image=str(image_path), image_file_sha256=hashlib.sha256(image_path.read_bytes()).hexdigest(),
                  quad=target["quad"], max_side=config["overlay_max_side"], trials=warp_trials,
                  median_ms={label: statistics.median(trial["warp_ms"] for trial in warp_trials if trial["mode"] == label)
                             for label in ("original", "one")}),
    )
    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(payload, encoding="utf-8")
    print(json.dumps(dict(output=str(args.output.resolve()), input_sha256=description["input_sha256"],
                          runtime=result["runtime"], ba_trials=trials, warp=result["warp"]),
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
