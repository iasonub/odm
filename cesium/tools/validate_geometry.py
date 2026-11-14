"""Validate a completed real-data session without invoking OpenSfM.

Run with the activated ODM Python. Exit 1 means a check failed; thresholds are
the repair prompt's values. --skip-images skips PNG decoding, not file checks.
"""
import argparse
from dataclasses import fields
import json
import math
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from realtime.config import Config
from realtime.footprint import ORDER, footprint_enu
from realtime.pair_geometry import ground_points
from realtime.report import distribution, finite_number, summarize
from realtime.state import load_manifest

TARGET_IDS = ("X_006_00048", "X_006_00049")


def strict_json(path):
    def reject_constant(value):
        raise ValueError("non-JSON constant: " + value)
    data = json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=reject_constant)
    json.dumps(data, allow_nan=False)  # Also rejects overflow, e.g. 1e999.
    return data


def in_range(value, lower, upper):
    return finite_number(value) and lower <= value <= upper


def artifact_path(url, directory):
    parts = urlsplit(url)
    if parts.scheme or parts.netloc:
        raise ValueError("expected a local artifact URL")
    path = (ROOT / unquote(parts.path).lstrip("/")).resolve()
    path.relative_to(directory.resolve())
    return path


def pose_arrays(item):
    pose = item["pose"]
    C, R = np.asarray(pose["C"], dtype=float), np.asarray(pose["R_wc"], dtype=float)
    if C.shape != (3,) or R.shape != (3, 3) or not np.isfinite(C).all() or not np.isfinite(R).all():
        raise ValueError("invalid published pose")
    if not finite_number(item.get("ground_alt_enu")):
        raise ValueError("missing published ground elevation")
    return C, R


def target_footprint(item, work, cameras, cfg):
    metadata = strict_json(work / "opensfm/exif" / (item["id"] + ".JPG.exif"))
    camera = cameras[metadata["camera"]]
    kind = camera["projection_type"]
    if kind not in ("brown", "perspective"):
        raise ValueError("target footprint supports brown/perspective cameras, got " + kind)
    W, H = int(metadata["width"]), int(metadata["height"])
    # OpenSfM normalized camera coordinates use max(width, height).
    focal = float(camera["focal_x"] if kind == "brown" else camera["focal"]) * max(W, H)
    C, R = pose_arrays(item)
    corners = footprint_enu(R, C, item["ground_alt_enu"], focal, W, H, cfg)
    polygon = np.asarray([corners[key] for key in ORDER], dtype=float)
    sides = np.linalg.norm(np.roll(polygon, -1, axis=0) - polygon, axis=1)
    width, height = float((sides[0] + sides[2]) / 2), float((sides[1] + sides[3]) / 2)
    data = dict(id=item["id"], rev=item.get("rev"), status=item.get("status"),
                agl_m=item.get("agl_m"), agl_from_published_pose_m=float(C[2] - item["ground_alt_enu"]),
                ground_alt_enu=item["ground_alt_enu"], ground_src=item.get("ground_src"),
                focal_px=focal, image_size=[W, H], footprint_enu_m=polygon.tolist(),
                edge_lengths_m=sides.tolist(), mean_width_m=width, mean_height_m=height,
                expected_approx_size_m=[114.0, 76.0],
                size_relative_deviation=[width / 114.0 - 1, height / 76.0 - 1],
                seam=item.get("seam"), rel=item.get("rel", []), msg=item.get("msg", ""))
    return data, polygon, C


def overlap_metrics(first, second, C1, C2):
    delta = C2[:2] - C1[:2]
    baseline = float(np.linalg.norm(delta))
    if baseline <= 0:
        raise ValueError("target pair has no horizontal GPS baseline")
    along = delta / baseline
    origin = (C1[:2] + C2[:2]) / 2
    a, b = first - origin, second - origin
    area1 = float(abs(cv2.contourArea(a.astype(np.float32))))
    area2 = float(abs(cv2.contourArea(b.astype(np.float32))))
    area, intersection = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    x1, x2 = a @ along, b @ along
    lengths = [float(np.ptp(x1)), float(np.ptp(x2))]
    common = max(0.0, float(min(x1.max(), x2.max()) - max(x1.min(), x2.min())))
    clipped_length = (float(np.ptp(intersection.reshape(-1, 2) @ along))
                      if area > 0 and intersection is not None else 0.0)
    return dict(horizontal_baseline_m=baseline, gps_along_unit_enu=along.tolist(),
                along_track_lengths_m=lengths, along_track_overlap_m=common,
                along_track_overlap_fraction=common / min(lengths),
                intersection_along_track_fraction=clipped_length / min(lengths),
                footprint_areas_m2=[area1, area2], intersection_area_m2=float(area),
                area_overlap_fraction=float(area) / min(area1, area2),
                definition="Along-track overlap is intersection of footprint projections onto the GPS baseline, divided by the shorter projected length. Area overlap is polygon intersection area divided by the smaller footprint area; they are different measures.")


def audit_pairs(items, work):
    by_name = {item["id"] + ".JPG": item for item in items}
    measured, errors, mismatches = [], [], []
    for item in items:
        saved = item.get("seam")
        if not isinstance(saved, dict):
            continue
        try:
            with np.load(work / "pairs" / (item["id"] + ".npz"), allow_pickle=False) as pair:
                ref = str(pair["ref"].item())
                b1, b2 = pair["b_ref"], pair["b_new"]
                if b1.ndim != 2 or b1.shape[1] != 3 or b1.shape != b2.shape or not np.isfinite(b1).all() or not np.isfinite(b2).all():
                    raise ValueError("invalid cached bearings")
                other = by_name[ref]
                C1, R1 = pose_arrays(other)
                C2, R2 = pose_arrays(item)
                g1, ok1 = ground_points(R1, C1, other["ground_alt_enu"], b1)
                g2, ok2 = ground_points(R2, C2, item["ground_alt_enu"], b2)
                distances = np.linalg.norm(g1 - g2, axis=1)
                distances = distances[ok1 & ok2 & np.isfinite(distances)]
                if not len(distances):
                    raise ValueError("no valid published ground intersections")
                row = dict(id=item["id"], ref=ref, n=len(distances),
                           median_m=float(np.median(distances)), p90_m=float(np.percentile(distances, 90)),
                           max_m=float(distances.max()))
                measured.append(row)
                same = saved.get("ref") == ref and saved.get("n") == row["n"]
                same = same and saved.get("measurement") == "published_tiles"
                same = same and all(finite_number(saved.get(key)) and
                                    math.isclose(saved[key], row[key], rel_tol=1e-9, abs_tol=1e-6)
                                    for key in ("median_m", "p90_m", "max_m"))
                if not same:
                    mismatches.append(dict(id=item["id"], saved=saved, recomputed=row))
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            errors.append(dict(id=item.get("id"), error=str(exc)))
    return dict(expected=sum(isinstance(i.get("seam"), dict) for i in items), checked=len(measured),
                errors=errors, mismatches=mismatches,
                median_m=distribution(i["median_m"] for i in measured),
                p90_m=distribution(i["p90_m"] for i in measured),
                max_m=distribution(i["max_m"] for i in measured), records=measured)


def audit_artifacts(items, directory, max_side, skip_images):
    result = dict(rendered=0, decoded=0, kml_parsed=0, png_errors=[], decode_errors=[], kml_errors=[])
    for item in items:
        if not item.get("png"):
            continue
        result["rendered"] += 1
        try:
            path = artifact_path(item["png"], directory)
            if not path.is_file():
                raise FileNotFoundError(str(path))
        except (OSError, ValueError, TypeError) as exc:
            result["png_errors"].append(dict(id=item["id"], error=str(exc)))
            path = None
        if path is not None and not skip_images:
            try:
                image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
                if image is None:
                    raise ValueError("PNG cannot be decoded")
                if image.ndim != 3 or image.shape[2] != 4:
                    raise ValueError("PNG does not have four channels")
                height, width = image.shape[:2]
                if [width, height] != item.get("tile_size") or max(width, height) > max_side:
                    raise ValueError("PNG dimensions disagree with manifest or max side")
                if not np.any(image[:, :, 3] > 0):
                    raise ValueError("PNG alpha is entirely transparent")
                result["decoded"] += 1
            except (OSError, ValueError, cv2.error) as exc:
                result["decode_errors"].append(dict(id=item["id"], error=str(exc)))
        try:
            ET.parse(artifact_path(item["kml"], directory))
            result["kml_parsed"] += 1
        except (OSError, ValueError, TypeError, KeyError, ET.ParseError) as exc:
            result["kml_errors"].append(dict(id=item["id"], error=str(exc)))
    return result


def validate(session_id, skip_images=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        raise ValueError("session must contain only ASCII letters, digits, underscore or hyphen")
    directory, work = ROOT / "output/live" / session_id, ROOT / "work" / session_id
    manifest = load_manifest(directory)
    saved = strict_json(work / "session.json")
    cfg = Config(**{key: value for key, value in saved.get("config", {}).items()
                    if key in {field.name for field in fields(Config)}})
    items = manifest["items"]
    summary = summarize(manifest, saved)
    by_id = {item["id"]: item for item in items}
    seam = summary["ba_window_seam"]["median_m"]
    lag = summary["metrics"].get("lag_s", {})
    checks = dict(strict_json=True, nonempty_session=bool(items),
                  session_matches=manifest.get("session") == session_id,
                  ground_source_accepted=summary["ground"]["src"] in ("ba_chain", "argument_enu", "absolute_minus_relative"),
                  all_records_complete=all(item.get("complete", True) for item in items),
                  ba_window_fraction=summary["ba_window_fraction"] >= .8,
                  prior_backlog_fraction=summary["prior_backlog_fraction"] <= .02,
                  ba_seam_median=in_range(seam["median"], 0, 1.5),
                  ba_seam_p90=in_range(seam["p90"], 0, 3.0),
                  final_lag_recorded_for_all=lag.get("n", 0) == len(items),
                  final_lag_median=in_range(lag.get("median"), 0, 3.0))
    targets, polygons, centers, target_errors = {}, [], [], []
    try:
        cameras = strict_json(work / "opensfm/camera_models.json")
        for name in TARGET_IDS:
            item = by_id[name]
            data, polygon, center = target_footprint(item, work, cameras, cfg)
            targets[name] = data
            polygons.append(polygon)
            centers.append(center)
            checks[name + "_agl"] = in_range(data["agl_m"], 118.0, 134.0)
            checks[name + "_ground"] = in_range(data["ground_alt_enu"], 4.0, 21.0)
            checks[name + "_agl_consistent"] = finite_number(data["agl_m"]) and math.isclose(
                data["agl_m"], data["agl_from_published_pose_m"], abs_tol=1e-6)
        overlap = overlap_metrics(*polygons, *centers)
        checks["target_along_track_overlap"] = in_range(overlap["along_track_overlap_fraction"], .4, .5)
    except (OSError, ValueError, KeyError, TypeError, cv2.error) as exc:
        target_errors.append(str(exc))
        overlap = None
    checks["target_geometry_available"] = not target_errors and len(targets) == 2
    pairs = audit_pairs(items, work)
    checks["pair_cache_recomputes_seams"] = pairs["checked"] > 0 and not pairs["errors"] and not pairs["mismatches"]
    # A window can optimize its first/reference frame before that frame has its own selected pair.
    # Count actual recomputed incident seams rather than manufacturing a per-frame measurement.
    measured_ids = {row["id"] for row in pairs["records"]}
    measured_ids.update(Path(row["ref"]).stem for row in pairs["records"])
    ba_without_seam = [item["id"] for item in items if item.get("status") == "ba_window" and item["id"] not in measured_ids]
    checks["ba_frames_have_seams"] = not ba_without_seam
    artifacts = audit_artifacts(items, directory, cfg.overlay_max_side, skip_images)
    checks["all_frames_rendered"] = artifacts["rendered"] == len(items) and bool(items)
    checks["png_files_exist"] = artifacts["rendered"] > 0 and not artifacts["png_errors"]
    checks["kml_parseable"] = artifacts["rendered"] > 0 and not artifacts["kml_errors"]
    if not skip_images:
        checks["png_dimensions_and_alpha"] = artifacts["decoded"] == artifacts["rendered"] and artifacts["decoded"] > 0
    return dict(session=session_id, accepted=all(checks.values()), checks=checks,
                skipped_checks=["png_dimensions_and_alpha"] if skip_images else [],
                thresholds=dict(agl_m=[118, 134], ground_alt_enu_m=[4, 21], along_track_overlap=[.4, .5],
                                ba_window_fraction_min=.8, prior_backlog_fraction_max=.02,
                                ba_frame_seam_median_max_m=1.5, ba_frame_seam_p90_max_m=3.0,
                                final_lag_median_max_s=3.0),
                notes=["The seam acceptance uses the cross-frame distribution of seam.median_m for ba_window frames, not pooled point errors.",
                       "Every ba_window frame must occur as an endpoint of a recomputed published-tile seam; a reference frame need not own a seam record.",
                       "Footprint approximately 114 x 76 m has no numerical tolerance in the prompt: dimensions and relative deviations are reported without inventing an acceptance gate.",
                       "Ground range 4..21 m interprets the prompt's 12..13 +/-8 m range; all heights use the session ENU axis.",
                       "Run after processing drains; a changing manifest/PNG set is not an atomic validation snapshot."],
                summary=summary, ba_without_seam=ba_without_seam,
                targets=targets, target_overlap=overlap, target_errors=target_errors,
                pair_cache=pairs, artifacts=artifacts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--skip-images", action="store_true", help="skip PNG decoding; still check file existence, KML and pair caches")
    parser.add_argument("--output", type=Path, help="also save the complete JSON report here")
    args = parser.parse_args(argv)
    try:
        result = validate(args.session, args.skip_images)
    except (OSError, ValueError, KeyError, TypeError, cv2.error) as exc:
        result = dict(session=args.session, accepted=False, checks={"input_valid": False}, error=str(exc))
    payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
