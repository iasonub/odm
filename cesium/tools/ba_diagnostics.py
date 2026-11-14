r"""Read a finished replay's published records; do not rerun geometry or alter the session.

Run from cesium under the ODM Python environment:
    python tools\ba_diagnostics.py --session ba674_20261114 --output docs\ba674_diagnostics.json

The all-attempt timing distribution includes cheap early rejections. Compare it
with accepted-window and current-frame-adjusted cohorts before judging BA cost.
"""
import argparse
import collections
import datetime
import json
import math
import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from realtime.report import distribution, finite_number, seam_summary
from realtime.state import load_manifest


STAGES = ("features", "match", "relative", "window", "ba", "warp", "sfm_total")
TARGETS = ("X_006_00048", "X_006_00049")


def strict_json(path):
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    json.dumps(value, allow_nan=False)
    return value


def dict_field(row, key):
    value = row.get(key)
    return value if isinstance(value, dict) else {}


def solve_ms(row):
    return dict_field(row, "timing_ms").get("ba")


def ba_value(row, key):
    return dict_field(row, "ba").get(key)


def cohort(rows):
    times = [solve_ms(row) for row in rows if finite_number(solve_ms(row))]
    shifts = [ba_value(row, "gps_shift_m") for row in rows
              if finite_number(ba_value(row, "gps_shift_m"))]
    return dict(
        records=len(rows),
        timing_ms_ba=distribution(times),
        timing_ms_ba_total=sum(times),
        timing_ms_ba_over_200=sum(value > 200 for value in times),
        timing_ms_ba_over_200_fraction=sum(value > 200 for value in times) / len(times) if times else None,
        gps_shift_m=distribution(shifts),
        gps_shift_m_over_3=sum(value > 3 for value in shifts),
        gps_shift_m_over_3_fraction=sum(value > 3 for value in shifts) / len(shifts) if shifts else None,
        rms_px=distribution(ba_value(row, "rms_px") for row in rows),
        n_points=distribution(ba_value(row, "n_points") for row in rows),
        n_cameras=distribution(ba_value(row, "n_cameras") for row in rows),
        n_free=distribution(ba_value(row, "n_free") for row in rows),
        iterations=distribution(ba_value(row, "iterations") for row in rows),
        n_obs=distribution(ba_value(row, "n_obs") for row in rows),
        records_without_stored_n_obs=sum(not finite_number(ba_value(row, "n_obs")) for row in rows),
        ground_pairs=distribution(ba_value(row, "ground_pairs") for row in rows),
        final_lag_s=distribution(row.get("lag_s") for row in rows),
        final_status_counts=dict(collections.Counter(str(row.get("status", "missing")) for row in rows)),
    )


def published_agl(row):
    center = dict_field(row, "pose").get("C")
    ground = row.get("ground_alt_enu")
    if (row.get("png") and isinstance(center, list) and len(center) == 3
            and finite_number(center[2]) and finite_number(ground)):
        return center[2] - ground
    return None


def target_record(row):
    prior, pose = dict_field(row, "pose_prior"), dict_field(row, "pose")
    center, gps, ground = pose.get("C"), prior.get("C"), row.get("ground_alt_enu")
    shift_xy = shift_z = gps_agl = None
    if (isinstance(center, list) and isinstance(gps, list) and len(center) == len(gps) == 3
            and all(finite_number(value) for value in center + gps)):
        shift_xy = math.hypot(center[0] - gps[0], center[1] - gps[1])
        shift_z = center[2] - gps[2]
    if isinstance(gps, list) and len(gps) == 3 and finite_number(gps[2]) and finite_number(ground):
        gps_agl = gps[2] - ground
    return dict(
        id=row.get("id"), status=row.get("status"), complete=row.get("complete"),
        png=row.get("png"), rev=row.get("rev"),
        published_pose=pose, pose_prior=prior,
        published_ground_alt_enu=ground, ground_src=row.get("ground_src"),
        published_agl_m=published_agl(row), record_agl_m=row.get("agl_m"), gps_based_agl_m=gps_agl,
        published_center_shift_xy_m=shift_xy, published_center_shift_z_m=shift_z,
        seam=row.get("seam"), ba=row.get("ba"), timing_ms=row.get("timing_ms"), lag_s=row.get("lag_s"),
    )


def summarize(session):
    manifest = load_manifest(ROOT / "output" / "live" / session)
    settings = strict_json(ROOT / "work" / session / "session.json")
    if manifest.get("session") != session:
        raise ValueError("requested session does not match manifest")
    rows = list(manifest.get("items", []))
    rows.sort(key=lambda row: (row.get("arrival_time", row.get("capture_time", 0)), str(row.get("id", ""))))
    attempts = [row for row in rows if isinstance(row.get("ba"), dict)]
    accepted = [row for row in attempts if ba_value(row, "ok") is True]
    current = [row for row in accepted if ba_value(row, "current_adjusted") is True]
    accepted_without_current = [row for row in accepted if ba_value(row, "current_adjusted") is False]
    accepted_current_unknown = [row for row in accepted if not isinstance(ba_value(row, "current_adjusted"), bool)]
    rejected = [row for row in attempts if ba_value(row, "ok") is False]
    unclassified = [row for row in attempts if not isinstance(ba_value(row, "ok"), bool)]
    rejected_by_reason = collections.defaultdict(list)
    for row in rejected:
        rejected_by_reason[str(ba_value(row, "reason") or "unknown")].append(row)
    by_status = collections.defaultdict(list)
    for row in rows:
        by_status[str(row.get("status", "missing"))].append(row)
    skipped = [row for row in rows if "跳过匹配" in str(row.get("msg", ""))]
    adjusted = [row for row in rows if row.get("status") == "ba_window"]
    image_rows = [row for row in rows if row.get("png")]
    timed_without_ba = [row for row in rows if finite_number(solve_ms(row)) and not isinstance(row.get("ba"), dict)]
    model = settings.get("ground_model", {})
    records = []
    for row in rows:
        records.append(dict(
            id=row.get("id"), status=row.get("status"), complete=row.get("complete"),
            seq=row.get("seq"), rev=row.get("rev"), png=row.get("png"),
            arrival_time=row.get("arrival_time"), capture_time=row.get("capture_time"),
            prior_latency_s=row.get("prior_latency_s"), lag_s=row.get("lag_s"),
            ba=row.get("ba"), timing_ms=dict_field(row, "timing_ms"),
            ground_alt_enu=row.get("ground_alt_enu"), ground_src=row.get("ground_src"),
            ground_settled=row.get("ground_settled"), agl_m=row.get("agl_m"),
            published_agl_m=published_agl(row), seam=row.get("seam"),
            matching_skipped="跳过匹配" in str(row.get("msg", "")), msg=row.get("msg", ""),
        ))
    return dict(
        session=session, generated_at_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        source=dict(manifest_directory=str(ROOT / "output" / "live" / session),
                    session_json=str(ROOT / "work" / session / "session.json"),
                    manifest_server_seq=manifest.get("server_seq")),
        interpretation=[
            "These are latest durable records read after replay, not a full publication/solve event history.",
            "all_attempts includes refusals before numerical optimization as well as solves; use ok_windows and current_frame_adjusted to assess accepted BA cost.",
            "ok_windows means engine.solve accepted a window; current_frame_adjusted additionally requires the current frame in changed.",
            "For accepted windows, current_adjusted=true, false, and missing/non-boolean are separate cohorts. Unknown flags are not inferred to mean the current frame was unchanged.",
            "gps_shift_m is each stored solve's maximum horizontal XY displacement among free window cameras; it is not XYZ error or an individual frame's displacement.",
            "A missing gps_shift_m remains absent from its distribution; rejected solves generally do not supply it.",
            "A ba_window final status can come from a later window, while that record's ba diagnostics still describe its own orientation job.",
            "seam distributions summarize per-frame statistics of published tiles, not a pool of all tie-point residuals.",
            "timing_ms.warp is the latest recorded successful render duration, including image read, warp, PNG and KML work. It is not the sum of all redraws.",
            "On the successful path, sfm_total stops after pose/track/session preparation and before final publish_tile. The exception path recomputes it while handling the failure, so it may include a failed render or publication. Degraded jobs can also have sfm_total.",
            "prior_latency_s is sampled immediately before the first state.publish and excludes that publication call; the record may contain no PNG. On the successful path lag_s is sampled before final publish_tile; on the exception path it is sampled before the error-record publication. Neither field measures browser latency, and later redraws do not refresh lag_s.",
            "matching_skipped uses the explicit '跳过匹配' message and includes prior_bias cases; prior_backlog status alone undercounts skipped matching.",
            "ground_model.samples contains pair fallback/seam diagnostics, not the BA chain_ground sample buffer.",
            "n_obs is reported only when actually present in a stored ba record; missing values are not reconstructed or inferred from n_points.",
            "slow_attempts lists timing and recorded problem size together. Co-occurrence alone does not establish why a solve was slow; online all-candidate tracks and offline one-cached-pair inputs may differ.",
        ],
        total_records=len(rows), complete_records=sum(row.get("complete", True) for row in rows),
        records_with_png=len(image_rows),
        final_status_counts={key: len(value) for key, value in sorted(by_status.items())},
        final_status_fractions={key: len(value) / len(rows) if rows else None for key, value in sorted(by_status.items())},
        matching_skipped=dict(count=len(skipped), fraction=len(skipped) / len(rows) if rows else None,
                              status_counts=dict(collections.Counter(str(row.get("status")) for row in skipped)),
                              ids=[row.get("id") for row in skipped]),
        ba=dict(
            attempted=len(attempts), accepted_windows=len(accepted), current_frame_adjusted=len(current),
            accepted_without_current_frame=len(accepted_without_current),
            accepted_current_frame_unknown=len(accepted_current_unknown), rejected=len(rejected), unclassified=len(unclassified),
            window_acceptance_rate=len(accepted) / len(attempts) if attempts else None,
            current_frame_adjustment_rate=len(current) / len(attempts) if attempts else None,
            cohorts={"all_attempts": cohort(attempts), "ok_windows": cohort(accepted),
                     "current_frame_adjusted": cohort(current), "ok_without_current_adjusted": cohort(accepted_without_current),
                     "ok_current_adjusted_unknown": cohort(accepted_current_unknown),
                     "rejected": cohort(rejected)},
            rejection_reason_counts={key: len(value) for key, value in sorted(rejected_by_reason.items())},
            by_rejection_reason={key: cohort(value) for key, value in sorted(rejected_by_reason.items())},
            slow_attempts=[dict(
                id=row.get("id"), status=row.get("status"), timing_ms_ba=solve_ms(row),
                ok=ba_value(row, "ok"), current_adjusted=ba_value(row, "current_adjusted"),
                reason=ba_value(row, "reason"), n_points=ba_value(row, "n_points"),
                n_cameras=ba_value(row, "n_cameras"), n_free=ba_value(row, "n_free"),
                iterations=ba_value(row, "iterations"), n_obs=ba_value(row, "n_obs"),
                n_obs_stored=finite_number(ba_value(row, "n_obs")), gps_shift_m=ba_value(row, "gps_shift_m"),
            ) for row in sorted((row for row in attempts if finite_number(solve_ms(row)) and solve_ms(row) > 200),
                                key=solve_ms, reverse=True)],
            timed_records_without_ba={"ids": [row.get("id") for row in timed_without_ba],
                                      "timing_ms_ba": distribution(solve_ms(row) for row in timed_without_ba)},
        ),
        timings=dict(
            stages_ms={key: distribution(dict_field(row, "timing_ms").get(key) for row in rows) for key in STAGES},
            first_publication_latency_s=distribution(row.get("prior_latency_s") for row in rows),
            final_record_lag_s=distribution(row.get("lag_s") for row in rows),
            non_skipped_matching_stages_ms={
                key: distribution(dict_field(row, "timing_ms").get(key) for row in rows
                                  if "跳过匹配" not in str(row.get("msg", "")))
                for key in STAGES},
            by_final_status={key: {"lag_s": distribution(row.get("lag_s") for row in group),
                                   "timing_ms_ba": distribution(solve_ms(row) for row in group)}
                             for key, group in sorted(by_status.items())},
        ),
        geometry=dict(all_published_seams=seam_summary(image_rows), ba_window_seams=seam_summary(adjusted),
                      published_ground_alt_enu=distribution(row.get("ground_alt_enu") for row in image_rows),
                      published_agl_m=distribution(published_agl(row) for row in image_rows),
                      ground_model=model),
        targets={name: target_record(next(row for row in rows if row.get("id") == name))
                 for name in TARGETS if any(row.get("id") == name for row in rows)},
        config=settings.get("config", {}),
        frames=records,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", default="ba674_20261114")
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "ba674_diagnostics.json")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.session):
        parser.error("session must contain only ASCII letters, digits, underscores or hyphens")
    result = summarize(args.session)
    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(str(temporary), str(args.output))
    print(json.dumps({"output": str(args.output.resolve()), "session": result["session"],
                      "total_records": result["total_records"], "final_status_counts": result["final_status_counts"],
                      "matching_skipped_count": result["matching_skipped"]["count"],
                      "ba": {key: value for key, value in result["ba"].items() if key != "slow_attempts"},
                      "slowest_10_ba_attempts": result["ba"]["slow_attempts"][:10],
                      "targets": result["targets"]},
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
