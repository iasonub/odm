r"""Measure TrackStore.connected on empty recent frames after replay finishes.

Run only after the parent confirms the final replay has exited:
  python work\ba_connected_diagnostics.py --session ba674_final_20261114 --profile --output work\ba_connected_diagnostics.json

Rebuilds cached tracks in a new process, without BaEngine.solve, solve_window,
image decoding, extraction, matching, or modifications to session/reference
files. The output report describes this reconstructed graph, not every cause
of the original worker's latency.
"""
import argparse
import cProfile
import io
import json
import os
from pathlib import Path
import pstats
import re
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def strict_json(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    json.dumps(value, allow_nan=False)
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", default="ba674_final_20261114")
    parser.add_argument("--expected-frames", type=int, default=674)
    parser.add_argument("--camera", help="default: camera of the last stored BA-attempt record")
    parser.add_argument("--profile", action="store_true", help="profile one additional connected call separately")
    parser.add_argument("--output", type=Path, default=ROOT / "work" / "ba_connected_diagnostics.json")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.session):
        parser.error("invalid session identifier")

    import numpy as np
    from realtime.state import load_manifest
    from realtime.window_ba import TrackStore

    manifest = load_manifest(ROOT / "output" / "live" / args.session)
    rows = sorted(manifest.get("items", []),
                  key=lambda row: (row.get("arrival_time", row.get("capture_time", 0)), str(row.get("id", ""))))
    if len(rows) != args.expected_frames or any(not row.get("complete", True) for row in rows):
        raise ValueError("refusing an incomplete replay: expected %d complete records, found %d records"
                         % (args.expected_frames, len(rows)))
    work = ROOT / "work" / args.session
    attempts = [row for row in rows if isinstance(row.get("ba"), dict)]
    if not attempts:
        raise ValueError("no stored BA-attempt records")
    metadata = {}
    for row in rows:
        path = work / "opensfm" / "exif" / (row["id"] + ".JPG.exif")
        if path.is_file():
            metadata[row["id"] + ".JPG"] = strict_json(path)
    last_name = attempts[-1]["id"] + ".JPG"
    camera = args.camera or metadata[last_name]["camera"]
    camera_rows = [row for row in rows if metadata.get(row["id"] + ".JPG", {}).get("camera") == camera]
    camera_names = {row["id"] + ".JPG" for row in camera_rows}
    attempt_rows = [row for row in attempts if row["id"] + ".JPG" in camera_names]
    attempt_by_name = {row["id"] + ".JPG": row for row in attempt_rows}
    store = TrackStore()
    found, missing, corrupt = [], [], []
    pair_count = 0
    started = time.perf_counter()
    for row in camera_rows:
        name = row["id"] + ".JPG"
        path = work / "tracks" / (row["id"] + ".npz")
        if not path.is_file():
            if name in attempt_by_name:
                missing.append(name)
            continue
        pairs = []
        try:
            with np.load(path, allow_pickle=False) as data:
                if int(data["version"].item()) != 1:
                    raise ValueError("unsupported tracks version")
                for index in range(int(data["count"].item())):
                    key = str(index) + "_"
                    ref = str(data[key + "ref"].item())
                    if ref not in camera_names:
                        continue
                    ids_a, ids_b = np.asarray(data[key + "i_ref"]), np.asarray(data[key + "i_new"])
                    a, b = np.asarray(data[key + "xy_ref"], float), np.asarray(data[key + "xy_new"], float)
                    if (ids_a.ndim != 1 or ids_b.shape != ids_a.shape or a.shape != (len(ids_a), 2)
                            or b.shape != a.shape or not np.isfinite(a).all() or not np.isfinite(b).all()
                            or ids_a.dtype.kind not in "iu" or ids_b.dtype.kind not in "iu"):
                        raise ValueError("invalid cached observation arrays")
                    pairs.append((ref, ids_a, a, name, ids_b, b))
        except Exception as exc:
            corrupt.append(dict(name=name, error=repr(exc)))
            continue
        for pair in pairs:
            store.add_pair(*pair)
        pair_count += len(pairs)
        found.append(name)
    rebuild_ms = (time.perf_counter() - started) * 1000
    empty = [name for name in attempt_by_name if not store.by_image.get(name)]
    if len(empty) < 8:
        raise ValueError("fewer than eight stored BA-attempt frames have no cached observations")
    selected = empty[-8:]
    latest_eight = list(attempt_by_name)[-8:]
    key_count = len(store.parent)
    graph = dict(
        manifest_records=len(rows), camera=camera, camera_records=len(camera_rows),
        stored_ba_attempt_frames=len(attempt_rows), historical_images_with_observations=len(store.by_image),
        feature_keys=key_count, xy_keys=len(store.xy),
        feature_keys_summed_by_image=sum(len(keys) for keys in store.by_image.values()),
        cached_pair_count=pair_count, track_archives_found=len(found), missing_attempt_archives=missing,
        corrupt_archives=corrupt, cache_complete_for_stored_attempts=not missing and not corrupt,
        rebuild_ms=rebuild_ms,
    )
    initial_parent = store.parent.copy()
    single_name = selected[-1]
    started = time.perf_counter()
    single_result = store.connected(single_name)
    single_ms = (time.perf_counter() - started) * 1000
    # Reset only this subprocess's union-find path-compression state outside
    # each measurement, so the single and eight-call batches share a baseline.
    store.parent = initial_parent.copy()
    batch_trials = []
    batch_started = time.perf_counter()
    for name in selected:
        started = time.perf_counter()
        result = store.connected(name)
        elapsed_ms = (time.perf_counter() - started) * 1000
        batch_trials.append(dict(name=name, elapsed_ms=elapsed_ms, connected_images=len(result), result_is_empty=not result))
    batch_ms = (time.perf_counter() - batch_started) * 1000
    profile = None
    if args.profile:
        store.parent = initial_parent.copy()
        profiler = cProfile.Profile()
        started = time.perf_counter()
        profile_result = profiler.runcall(store.connected, single_name)
        elapsed_ms = (time.perf_counter() - started) * 1000
        stream = io.StringIO()
        stats = pstats.Stats(profiler, stream=stream).sort_stats("cumulative")
        stats.print_stats(15)
        find_calls = []
        for (filename, line, function), (primitive, total, self_s, cumulative_s, callers) in stats.stats.items():
            if function == "_find":
                find_calls.append(dict(filename=filename, line=line, function=function,
                                       primitive_calls=primitive, total_calls=total,
                                       self_time_s=self_s, cumulative_time_s=cumulative_s))
        profile = dict(name=single_name, elapsed_ms_with_profiler=elapsed_ms,
                       result_is_empty=not profile_result, find_functions=find_calls,
                       total_find_calls=sum(entry["total_calls"] for entry in find_calls),
                       top_functions=stream.getvalue())
    selected_records = [dict(name=name, observation_keys=len(store.by_image.get(name, [])),
                             status=attempt_by_name[name].get("status"),
                             ba=attempt_by_name[name].get("ba"),
                             stored_timing_ms_ba=attempt_by_name[name].get("timing_ms", {}).get("ba"),
                             matching_skipped="跳过匹配" in str(attempt_by_name[name].get("msg", "")))
                        for name in selected]
    report = dict(
        session=args.session, python=sys.executable, numpy=np.__version__,
        graph=graph, selected_empty_frames=selected_records,
        latest_eight_stored_attempt_frames=latest_eight,
        selected_are_latest_eight_stored_attempts=selected == latest_eight,
        measurements=dict(single=dict(name=single_name, elapsed_ms=single_ms, result_is_empty=not single_result),
                          eight_calls=dict(elapsed_ms=batch_ms, calls=batch_trials), profile=profile),
        source_inference=dict(
            connected="TrackStore.connected constructs empty roots for an unobserved image, then still scans every historical by_image entry and calls _find for each feature key.",
            solve_order="BaEngine.solve calls connected for all active frames before its weak-camera/too-few-points removal.",
            expected_find_calls_for_one_empty_frame=key_count,
            expected_find_calls_for_eight_empty_frames=8 * key_count,
        ),
        limitations=[
            "This measures a newly reconstructed cached graph in a separate process after replay, not the original worker's scheduler state or a complete BA call.",
            "No BaEngine.solve or solve_window is called. TrackStore construction and path compression change only subprocess memory.",
            "Source control-flow inference and measured connected timings/profile counts are reported separately; these results alone do not explain every component of recorded BA or queue latency.",
            "The selected frames have zero keys in the reconstructed store. Compare selected_are_latest_eight_stored_attempts to distinguish the final window from another set of empty frames.",
            "Missing or corrupt track archives make this graph incomplete relative to the live engine; the report lists such gaps explicitly.",
            "The profiler adds overhead. Its elapsed time must not be substituted for the unprofiled single/eight-call measurements.",
            "Historical timing_ms.ba includes all engine.solve bookkeeping and any numerical solve; recorded too_few_points may therefore still have substantial bookkeeping time.",
        ],
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
