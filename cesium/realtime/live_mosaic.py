"""Run from an activated ODM environment: python -m realtime.live_mosaic."""
import argparse
import copy
from collections import deque
from dataclasses import asdict
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import sys
import threading
import time
import traceback
import zipfile

from .config import Config

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger(__name__)


def save_pair_bearings(path, ref, b_ref, b_new):
    """Replace the optional seam cache only after the complete archive is durable."""
    import numpy as np

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".npz.tmp")
    try:
        with temporary.open("wb") as stream:
            np.savez_compressed(stream, ref=ref, b_ref=b_ref, b_new=b_new)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            LOG.warning("像对缓存临时文件暂时无法清理：%s", temporary)


def parser():
    p = argparse.ArgumentParser(description="逐张 OpenSfM 定向及 Cesium 实时贴图")
    p.add_argument("--odm-root")
    p.add_argument("--watch", default=str(ROOT.parent / "incoming"))
    p.add_argument("--ground-alt", type=float, help="地面高程（米，与照片 GPS 高度同一基准）；给定后不再自动估计")
    p.add_argument("--assumed-agl", type=float, default=0.0,
                   help="计划航高（米，相对地面）。只在影像推算出地面高程之前临时使用；不给则先不贴图")
    p.add_argument("--session")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--pattern", default=Config.pattern)
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--feature-type", default=Config.feature_type)
    p.add_argument("--feature-process-size", type=int, default=Config.feature_process_size)
    p.add_argument("--overlay-max-side", type=int, default=1536)
    p.add_argument("--backlog-policy", choices=("all", "latest"), default="latest")
    p.add_argument("--max-lag-s", type=float, default=5.0)
    p.add_argument("--exit-when-idle", type=float, default=0, help="测试用：队列清空且目录稳定 N 秒后退出")
    return p


def restore_work(state, sfm, work, watcher, tiles, order):
    """Restore completed references and in-flight jobs from durable image copies.

    `tiles` / `order` receive every restored image so that it can be re-drawn when the ground moves.
    """
    from .pose import Pose

    corrected, jobs, warnings = {}, deque(), []
    for saved in sorted(state.snapshot_since(0)["items"], key=lambda row: row.get("capture_time", 0)):
        path = Path(work) / "images" / (saved["id"] + ".JPG")
        source = Path(saved["source_key"]) if saved.get("source_key") else None
        complete = saved.get("complete", True)
        if complete and not saved.get("pose_prior"):
            continue
        if not path.exists():
            if not complete and not (source and source.is_file()):
                record = copy.deepcopy(saved)
                record.update(complete=True, rev=record.get("rev", 0) + 1,
                              status="skipped:gone", msg=record.get("msg", "") + "; 恢复时源图与工作副本均不存在")
                state.publish(record)
                watcher.mark_seen(saved.get("source_key"), saved.get("fingerprint"))
            continue
        try:
            name, _, prior, focal = sfm.ingest(path, saved.get("capture_time", 0))
            # Preserve the original assumed heading, even when arrival and
            # capture orders differed before the interruption.
            original = saved.get("pose_prior", {})
            prior = Pose(original.get("C", prior.C), original.get("R_wc", prior.R),
                         prior.H, prior.Gs, prior.capture_time, original.get("src", prior.src),
                         prior.gps_accuracy_m)
            sfm.priors[name] = prior
            if complete and sfm.data.features_exist(name):
                sfm.done.append(name)
            pose = saved.get("pose", {})
            corrected[name] = Pose(pose.get("C", prior.C), pose.get("R_wc", prior.R),
                                   prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
            record = copy.deepcopy(saved)
            drawn = bool(saved.get("png"))
            status = saved.get("status", "prior")
            tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                               initial=(corrected[name], "prior" if status == "waiting_scale" else status),
                               pose_status="prior" if status == "waiting_scale" else status,
                               drawn=corrected[name] if drawn else None,
                               ground_used=saved.get("ground_alt_enu") if drawn else None,
                               settled=drawn and bool(saved.get("ground_settled")))
            order.append(name)
            if not complete:
                record["resumed_at"] = time.time()
                record["msg"] = record.get("msg", "") + "; 从工作副本恢复未完成任务"
                watcher.mark_seen(saved.get("source_key"), saved.get("fingerprint"))
                jobs.append((record, name, prior, focal, path))
        except Exception as exc:
            message = "恢复参考帧失败 " + saved["id"] + ": " + str(exc)
            LOG.warning(message)
            warnings.append(message)
            # If the original still exists, the watcher can copy it again.
            # Otherwise preserve any previously published prior and finish the
            # failed job without preventing the rest of the session starting.
            if not complete and not (source and source.is_file()):
                record = copy.deepcopy(saved)
                record.update(complete=True, rev=record.get("rev", 0) + 1,
                              status="prior" if record.get("png") else "skipped:resume_error",
                              msg=record.get("msg", "") + "; " + message)
                state.publish(record)
                watcher.mark_seen(saved.get("source_key"), saved.get("fingerprint"))
    state.set_runtime(resume_warnings=warnings, queue_length=len(jobs), busy=bool(jobs))
    return corrected, jobs


def run(args, cfg):
    import numpy as np
    from .footprint import footprint_enu, warp_to_geographic, read_image, write_png, FootprintError
    from .ground_model import GroundModel
    from .pair_geometry import ground_points
    from .pose import (Pose, ypr_from_R_wc, pose_delta, decide_ex, settle_pair, update_bias, rotation_angle,
                       PRIOR_LIKE)
    from .osfm_session import Session, SkipImage
    from .state import State
    from .watcher import Watcher, copy_event
    from .server import make_server
    from output.img2kml import write_kml

    if args.resume and not args.session:
        raise ValueError("--resume 必须同时指定 --session")
    session_id = args.session or time.strftime("%Y%m%d_%H%M%S")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session_id):
        raise ValueError("session 只能使用 ASCII 字母、数字、下划线或连字符")
    output, work = ROOT / "output/live" / session_id, ROOT / "work" / session_id
    state = State(session_id, output, resume=args.resume,
                  compact_interval_s=getattr(cfg, "state_compact_interval_s", 5.0))
    for sub in ("overlays", "kml"):
        (output / sub).mkdir(exist_ok=True)
    (work / "images").mkdir(parents=True, exist_ok=True)
    options_path = work / "session.json"
    original = {}
    if args.resume and options_path.exists():
        original = json.loads(options_path.read_text(encoding="utf-8"))
        for key in ("feature_type", "feature_process_size", "feature_min_frames"):
            saved = original.get("config", {}).get(key, getattr(cfg, key))
            if "--" + key.replace("_", "-") in args.explicit_options and getattr(cfg, key) != saved:
                raise ValueError("恢复 session 不能更改特征配置：" + key)
            setattr(cfg, key, saved)
        if original.get("ground_src") == "gps_minus_30_assumed":
            raise ValueError("该 session 由旧版本生成：地面高程是“首张 GPS 高度减 30 米”的假设值，贴图尺度不可信。请新建 session 重新处理")
        if args.ground_alt is None:
            args.ground_alt = original.get("ground_alt")
        elif original.get("ground_alt") != args.ground_alt:
            raise ValueError("恢复 session 时地面高程必须与原值相同")
    else:
        options_path.write_text(json.dumps({"ground_alt": args.ground_alt, "config": asdict(cfg)}, indent=2), encoding="utf-8")
    watcher = Watcher(args.watch, cfg, state)
    incoming = queue.Queue()
    stop, ready = threading.Event(), threading.Event()
    failure = []
    state.set_runtime(queue_length=0, busy=False, ground_alt=args.ground_alt)
    server = make_server(ROOT, state, cfg.port)

    def worker():
        try:
            sfm = Session(work / "opensfm", cfg, args.ground_alt)
            if args.resume and original.get("ground_model"):
                restored = GroundModel.from_json(original["ground_model"], window=cfg.ground_window,
                                                 tol_m=cfg.reproject_tol_m, tol_frac=cfg.reproject_tol_frac,
                                                 stable_pairs=cfg.ground_stable_pairs)
                if restored.known:
                    sfm.ground = restored
            elif args.resume and original.get("ground_src") in GroundModel.FIXED:
                sfm.ground.set_fixed(original["ground_alt_enu"], original["ground_src"])
            # name -> dict(record, prior, focal, path,
            #              initial=(Pose, status) shown before orientation, pose_status=status of corrected[name],
            #              drawn=Pose of the PNG on disk or None, ground_used, settled)
            tiles, order = {}, []
            redraw = deque()                 # tiles to (re)draw whatever their age: new attitude / never drawn
            corrected, jobs = restore_work(state, sfm, work, watcher, tiles, order)
            redraw.extend(name for name in order if not tiles[name]["record"].get("png"))
            state.set_runtime(ground_src=sfm.ground_src, ground_alt_enu=sfm.ground_alt)
            bias = None
            retired = []
            ready.set()

            def refresh_seam(name):
                """Measure the two PNGs with their own published poses and ground planes."""
                tile = tiles[name]
                record = tile["record"]
                pair = tile.get("seam_pair")
                if pair is None and not tile.get("seam_cache_failed"):
                    pair_path = work / "pairs" / (Path(name).stem + ".npz")
                    if pair_path.is_file():
                        try:
                            with np.load(pair_path, allow_pickle=False) as data:
                                ref = str(data["ref"].item())
                                b_ref = np.asarray(data["b_ref"], dtype=float)
                                b_new = np.asarray(data["b_new"], dtype=float)
                            if (b_ref.ndim != 2 or b_ref.shape[1] != 3 or b_new.shape != b_ref.shape
                                    or not np.all(np.isfinite(b_ref)) or not np.all(np.isfinite(b_new))):
                                raise ValueError("invalid bearing arrays")
                            pair = (ref, b_ref, b_new)
                            tile["seam_pair"] = pair
                        except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile) as exc:
                            tile["seam_cache_failed"] = True
                            record.pop("seam", None)
                            record["msg"] = record.get("msg", "") + "; 接缝缓存读取失败: " + str(exc)
                            LOG.warning("接缝缓存读取失败，保留影像 %s: %s", name, exc)
                            return True
                if pair is None:
                    return False
                ref, b_ref, b_new = pair
                other = tiles.get(ref)
                seam = None
                if other and tile["drawn"] is not None and other["drawn"] is not None:
                    a, b = other["drawn"], tile["drawn"]
                    g1, ok1 = ground_points(a.R, a.C, other["ground_used"], b_ref)
                    g2, ok2 = ground_points(b.R, b.C, tile["ground_used"], b_new)
                    errors = np.linalg.norm(g1 - g2, axis=1)
                    errors = errors[ok1 & ok2 & np.isfinite(errors)]
                    if len(errors):
                        seam = dict(ref=ref, median_m=float(np.median(errors)),
                                    p90_m=float(np.percentile(errors, 90)), max_m=float(errors.max()),
                                    n=len(errors), ground_ref=other["ground_used"],
                                    ground_new=tile["ground_used"], measurement="published_tiles")
                changed = record.get("seam") != seam
                if seam is None:
                    record.pop("seam", None)
                else:
                    record["seam"] = seam
                return changed

            def save_session():
                original.update(ground_alt=args.ground_alt, ground_alt_enu=sfm.ground.value,
                                ground_src=sfm.ground.src, ground_model=sfm.ground.to_json(), config=asdict(cfg))
                temporary = options_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(original, indent=2), encoding="utf-8")
                os.replace(str(temporary), str(options_path))
                state.set_runtime(ground_src=sfm.ground.src, ground_alt_enu=sfm.ground.value,
                                  ground_pairs=len(sfm.ground.samples), ground_spread_m=sfm.ground.spread())

            def pose_record(prior, C, R):
                lat, lon, alt = sfm.reference.to_lla(*C)
                yaw, pitch, roll = ypr_from_R_wc(R)
                return dict(lat=float(lat), lon=float(lon), alt=float(alt), yaw=float(yaw),
                            pitch=float(pitch), roll=float(roll), src=prior.src,
                            C=np.asarray(C).tolist(), R_wc=np.asarray(R).tolist())

            def render(record, name, prior, C, R, focal, path):
                start = time.perf_counter()
                d = sfm.exifs[name]
                corners = footprint_enu(R, C, sfm.ground_alt, focal, d["width"], d["height"], cfg)
                ll = {key: sfm.reference.to_lla(x, y, sfm.ground_alt)[:2] for key, (x, y) in corners.items()}
                image, rectangle, size = warp_to_geographic(read_image(path), ll, cfg.overlay_max_side)
                filename = record["id"] + "_r" + str(record["rev"]) + ".png"
                write_png(output / "overlays" / filename, image)
                rendered = dict(png="/output/live/" + session_id + "/overlays/" + filename,
                              rect=list(rectangle), tile_size=list(size),
                              quad=[[float(ll[k][1]), float(ll[k][0])] for k in ("ll", "lr", "ur", "ul")],
                              pose=pose_record(prior, C, R), delta=pose_delta(prior, C, R),
                              ground_alt_enu=float(sfm.ground.value), ground_src=sfm.ground.src,
                              ground_settled=bool(sfm.ground.reliable), agl_m=float(C[2] - sfm.ground.value))
                w, s, e, n = rectangle
                kml_path = output / "kml" / (record["id"] + ".kml")
                kml_temp = kml_path.with_suffix(".kml.tmp")
                write_kml(kml_temp, record["id"],
                          "../overlays/" + filename,
                          {"ll": (w, s), "lr": (e, s), "ur": (e, n), "ul": (w, n)},
                          {"rotation_deg": 0, "image_size": str(size[0]) + "x" + str(size[1])}, mode="box")
                os.replace(str(kml_temp), str(kml_path))
                # Preserve the old record until both artifacts have been written.
                # In particular a KML error must not publish a new PNG/pose while
                # the tile's drawn pose still describes the preceding revision.
                rendered["kml"] = "/output/live/" + session_id + "/kml/" + record["id"] + ".kml"
                record.update(rendered)
                record["timing_ms"]["warp"] = (time.perf_counter() - start) * 1000

            def publish_tile(name, draw=True):
                """Publish the current pose of one image; draw it when the ground height is known."""
                tile = tiles[name]
                record, pose = tile["record"], corrected[name]
                previous_png, previous_rev = record.get("png"), record.get("rev", 0)
                previous_record = copy.deepcopy(record)
                previous_drawn = {key: tile[key] for key in ("drawn", "ground_used", "settled")}
                try:
                    record["rev"] = previous_rev + 1
                    if draw and sfm.ground.known:
                        render(record, name, tile["prior"], pose.C, pose.R, tile["focal"], tile["path"])
                        tile.update(drawn=pose, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                    # A guessed pose without a picture is shown as "waiting", whatever the guess is called.
                    waiting = not record.get("png") and tile["pose_status"] in PRIOR_LIKE
                    record["status"] = "waiting_scale" if waiting else tile["pose_status"]
                    refresh_seam(name)
                    state.publish(record)
                except Exception:
                    # Keep aliases held by the pending job and tiles in sync.
                    record.clear()
                    record.update(previous_record)
                    tile.update(previous_drawn)
                    raise
                if draw and sfm.ground.known and name in redraw:
                    redraw.remove(name)
                # The current tile is committed. Later diagnostic errors must
                # never send it through the orientation rollback path.
                if previous_png and previous_png != record.get("png"):
                    retired.append((time.monotonic()+30, output / "overlays" / Path(previous_png).name))
                # A reference redraw changes the measured seam of its dependants, too.
                for other_name, other in tiles.items():
                    seam_ref = other.get("seam_pair", (other["record"].get("seam", {}).get("ref"),))[0]
                    if other_name != name and seam_ref == name:
                        refreshed = False
                        try:
                            changed = refresh_seam(other_name)
                            refreshed = True
                            if changed:
                                other["record"]["rev"] += 1
                                state.publish(other["record"])
                        except Exception as exc:
                            if not refreshed:
                                other["record"].pop("seam", None)
                            other["record"]["msg"] = other["record"].get("msg", "") + "; 接缝更新失败: " + str(exc)
                            other["record"]["rev"] += 1
                            try:
                                state.publish(other["record"])
                            except Exception:
                                LOG.exception("接缝诊断暂时无法发布 %s", other_name)
                            LOG.warning("接缝更新失败，保留已发布贴图 %s: %s", name, exc)

            def reproject_stale(limit):
                """(Re)draw at most `limit` tiles and return how many were drawn.

                First the tiles queued in `redraw` (attitude changed, or never drawn because the scale was
                unknown), then the newest tiles that were drawn before the ground estimate had settled and
                whose height is now out of date. Tiles drawn with a settled estimate keep their own height:
                over slowly changing terrain the running median follows the aircraft.
                """
                if not sfm.ground.known:
                    return 0
                drawn = 0
                for name in list(redraw) + list(reversed(order[-cfg.reproject_last_n:])):
                    if drawn >= limit:
                        break
                    tile, forced = tiles.get(name), name in redraw
                    if forced:
                        redraw.remove(name)
                    if tile is None:
                        continue
                    agl = float(corrected[name].C[2] - sfm.ground.value)
                    if not forced and tile.get("failed_ground") == sfm.ground.value:
                        continue
                    if not forced and (tile["settled"] or not sfm.ground.stale(tile["ground_used"], agl)):
                        continue
                    try:
                        publish_tile(name)
                    except (FootprintError, OSError) as exc:
                        # Not retried until the ground moves again.
                        tile["failed_ground"] = sfm.ground.value
                        tile["record"]["msg"] = tile["record"].get("msg", "") + "; 重投影失败: " + str(exc)
                        tile["record"]["rev"] += 1
                        state.publish(tile["record"])
                    drawn += 1
                return drawn

            def heading_hint(prior):
                """Image-up azimuth of the georeferenced frame nearest in time; None before the first one."""
                best = None
                for other in order[-20:]:
                    if tiles[other]["pose_status"] in PRIOR_LIKE:
                        continue
                    gap = abs(corrected[other].capture_time - prior.capture_time)
                    if best is None or gap < best[0]:
                        best = (gap, other)
                return None if best is None else float(ypr_from_R_wc(corrected[best[1]].R)[0])

            def same_pose(a, b):
                return (a is not None and float(np.linalg.norm(a.C - b.C)) < 0.01
                        and rotation_angle(a.R @ b.R.T) < 0.02)

            def usable_bias(name, prior):
                """The learned offset only means something on top of a real attitude or a real flight direction."""
                return bias if prior.src == "opk" or sfm.track_yaw_ok.get(name) else None

            def pair_summary(geom):
                if not isinstance(geom, dict):
                    return {}
                # Keep failures and scalar diagnostics; rotation arrays stay in memory.
                return {"geom": {key: value for key, value in geom.items()
                                 if isinstance(value, (str, bool, int, float, list))
                                 and (not isinstance(value, float) or math.isfinite(value))}}

            while not stop.is_set() or not incoming.empty() or jobs:
                while retired and retired[0][0] <= time.monotonic():
                    _, old_png = retired.pop(0)
                    try:
                        old_png.unlink(missing_ok=True)
                    except OSError:
                        LOG.warning("旧贴图暂时被占用，稍后重试：%s", old_png)
                        retired.append((time.monotonic()+30, old_png))
                # Publish all newly arrived priors before another orientation job.
                if not incoming.empty():
                    event = incoming.get()
                    record = dict(id=event.id, rev=0, status="prior", source_key=event.source_key,
                                  fingerprint=event.fingerprint, replaces=event.replaces,
                                  capture_time=event.capture_time, arrival_time=event.arrival_time,
                                  timing_ms={}, rel=[], msg="", complete=False)
                    state.set_runtime(busy=True, queue_length=incoming.qsize()+len(jobs))
                    name = None
                    try:
                        if event.error:
                            raise SkipImage(event.error)
                        path = copy_event(event, work / "images")
                        name, d, prior, focal = sfm.ingest(path, event.capture_time)
                        if sfm.ground.src != original.get("ground_src"):
                            save_session()
                        record["pose_prior"] = pose_record(prior, prior.C, prior.R)
                        if prior.src == "nadir_assumed":
                            record["msg"] = "无姿态元数据：先按垂直向下、图像上方朝航向显示，随后由相对定向和 GPS 基线求姿态"
                        initial, status0 = prior, "prior"
                        if prior.src != "opk":
                            # No attitude metadata: start from the camera-to-track offset learned from the
                            # frames already georeferenced (mount tilt, image-up direction, crab angle).
                            status0, C0, R0, _ = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            initial = Pose(C0, R0, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                        record["status"] = status0
                        corrected[name] = initial
                        tiles[name] = dict(record=record, prior=prior, focal=focal, path=path,
                                           initial=(initial, status0), pose_status=status0, drawn=None,
                                           ground_used=None, settled=False)
                        if sfm.ground.known:
                            render(record, name, prior, initial.C, initial.R, focal, path)
                            tiles[name].update(drawn=initial, ground_used=sfm.ground.value, settled=sfm.ground.reliable)
                            if sfm.ground.src == "assumed_agl":
                                record["msg"] += "；地面高程暂按 --assumed-agl，影像推算出结果后自动更新"
                        else:
                            # No height source yet: publish without a picture instead of inventing a scale.
                            record["status"] = "waiting_scale"
                            record["msg"] += "；地面高程未知，等第一对重叠影像推算出尺度后再贴图"
                            redraw.append(name)
                        record["prior_latency_s"] = time.time() - event.arrival_time
                        record["lag_s"] = record["prior_latency_s"]
                        state.publish(record)
                        order.append(name)
                        jobs.append((record, name, prior, focal, path))
                    except Exception as exc:
                        if name is not None:
                            tiles.pop(name, None)
                            corrected.pop(name, None)
                            if name in redraw:
                                redraw.remove(name)
                        reason = exc.reason if isinstance(exc, SkipImage) else "footprint" if isinstance(exc, FootprintError) else "gone" if isinstance(exc, FileNotFoundError) else "error"
                        record.update(status="skipped:"+reason, msg=str(exc), complete=True, lag_s=time.time()-event.arrival_time)
                        state.publish(record)
                        if reason == "error":
                            LOG.exception("入库失败 %s", event.id)
                    finally:
                        incoming.task_done()
                    continue
                if jobs:
                    record, name, prior, focal, path = jobs.popleft()
                    prior_record = copy.deepcopy(record)
                    start = time.perf_counter()
                    state.set_runtime(busy=True, queue_length=incoming.qsize()+len(jobs))
                    try:
                        lag = time.time() - record.get("resumed_at", record["arrival_time"])
                        win, rels, used = None, [], None
                        behind = cfg.backlog_policy == "latest" and lag > cfg.max_lag_s
                        # Until the scale is reliable every frame is oriented: without it nothing can be drawn.
                        if behind and lag > cfg.backlog_skip_factor * cfg.max_lag_s and sfm.ground.reliable:
                            # Hopelessly behind: no matching. Skipped frames are not references afterwards.
                            status, C, R, used = decide_ex(prior, None, [], usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            if status == "prior":
                                status = "prior_backlog"
                            record["msg"] += "；积压：跳过匹配"
                        else:
                            # Moderately behind: match the previous frame only. With < 50 % forward overlap
                            # skipping a frame would break the chain, because only neighbours overlap.
                            win, rels, timings = sfm.orient(name, yaw_hint=heading_hint(prior),
                                                            max_candidates=1 if behind else None)
                            record["timing_ms"].update(timings)
                            if sfm.last_errors:
                                record["msg"] += "; " + "; ".join(sfm.last_errors)
                            record["rel"] = [dict(ref=r.ref, n_matches=r.n_matches, n_inl=r.n_inl, method=r.method,
                                                  angle_deg=r.angle_deg, **pair_summary(r.geom)) for r in rels]
                            status, C, R, used = decide_ex(prior, win, rels, usable_bias(name, prior), corrected, cfg,
                                                           priors=sfm.priors)
                            if win and status != "sfm_window":
                                record["msg"] += "；窗口解超出门限，已降级"
                        tile = tiles[name]
                        corrected[name] = Pose(C, R, prior.H, prior.Gs, prior.capture_time, prior.src, prior.gps_accuracy_m)
                        statuses = {other: item["pose_status"] for other, item in tiles.items()}
                        settled = settle_pair(status, C, R, used, rels, corrected, sfm.priors, statuses, sfm.ground, cfg)
                        for ref, ref_status in settled["realigned"].items():
                            if ref in tiles:                          # re-draw with the attitude it just received
                                tiles[ref]["pose_status"] = ref_status
                                tiles[ref]["record"]["complete"] = True
                                if ref not in redraw:
                                    redraw.append(ref)
                        if settled["ground_pairs"]:
                            record["ground_pairs"] = settled["ground_pairs"]
                            save_session()
                        if used is not None and used.b_ref is not None:
                            tile["seam_pair"] = (used.ref, used.b_ref, used.b_new)
                            tile.pop("seam_cache_failed", None)
                            try:
                                save_pair_bearings(work / "pairs" / (Path(name).stem + ".npz"),
                                                   used.ref, used.b_ref, used.b_new)
                            except OSError as exc:
                                record["msg"] += "; 接缝缓存保存失败: " + str(exc)
                                LOG.warning("接缝缓存保存失败，保留本次定向 %s: %s", name, exc)
                        tile["pose_status"] = status
                        record["complete"] = True
                        record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                        record["lag_s"] = time.time() - record["arrival_time"]
                        if prior.src == "opk":
                            learn = status in ("sfm_window", "pair_aligned", "relative_chain")
                        else:
                            # Camera-to-track offset: only from georeferenced frames whose prior heading is a
                            # real flight direction (not the first frame of a flight or of a strip).
                            learn = status in ("sfm_window", "pair_aligned") and bool(sfm.track_yaw_ok.get(name))
                        if learn:
                            bias = update_bias(bias, prior, C, R)
                            sfm.mount = bias.dR
                        # Publishing is the last step: a failure before it leaves the previous revision untouched.
                        agl = float(C[2] - sfm.ground.value) if sfm.ground.known else 0.0
                        publish_tile(name, draw=not same_pose(tile["drawn"], corrected[name])
                                     or sfm.ground.stale(tile["ground_used"], agl))
                        if not record.get("png") and name not in redraw:
                            redraw.append(name)                       # drawn as soon as the scale is known
                    except Exception as exc:
                        # Keep what was on screen before this job: the pose shown at ingest and its picture.
                        timings = record["timing_ms"]
                        record = prior_record
                        record["timing_ms"].update(timings)
                        tile = tiles[name]
                        corrected[name], tile["pose_status"] = tile["initial"]
                        record.update(status=tile["pose_status"] if record.get("png") else "waiting_scale",
                                      rev=record.get("rev", 0) + 1, complete=True,
                                      msg=record["msg"] + "; SfM: " + str(exc))
                        record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                        record["lag_s"] = time.time() - record["arrival_time"]
                        tile["record"] = record
                        if not same_pose(tile["drawn"], corrected[name]) and name not in redraw:
                            redraw.append(name)                       # also covers "never drawn"
                        state.publish(record)
                        LOG.exception("SfM 失败，保留先验 %s", name)
                    state.set_runtime(last_timing_ms=record["timing_ms"], lag_s=record["lag_s"])
                    LOG.info("%s %s lag=%.2fs", record["id"], record["status"], record["lag_s"])
                    reproject_stale(cfg.max_reproject_per_cycle)
                elif not reproject_stale(cfg.max_reproject_per_cycle):
                    state.set_runtime(busy=False, queue_length=0)
                    stop.wait(.05)
            sfm.matching.clear_cache()
            for _, old_png in retired:
                try:
                    old_png.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("停止时保留被占用的旧贴图：%s", old_png)
        except BaseException:
            failure.append(traceback.format_exc())
            ready.set()
            stop.set()

    thread = threading.Thread(target=worker, name="opensfm-worker")
    thread.start()
    ready.wait()
    if failure:
        server.server_close()
        state.close()
        raise RuntimeError(failure[0])
    http_thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    http_thread.start()
    LOG.info("session=%s 浏览器 http://127.0.0.1:%d/output/viewer.html?live=1", session_id, cfg.port)
    last_activity = time.monotonic()
    try:
        while not stop.is_set():
            events = watcher.scan()
            for event in events:
                incoming.put(event)
            if events or state.status().get("busy") or incoming.unfinished_tasks or watcher.pending_count:
                last_activity = time.monotonic()
            state.set_runtime(watching=str(Path(args.watch).resolve()), pending_files=watcher.pending_count)
            if args.exit_when_idle and time.monotonic() - last_activity >= args.exit_when_idle:
                break
            stop.wait(cfg.poll_interval_s)
    except KeyboardInterrupt:
        LOG.info("正在等待已入队任务完成；未完成记录可用 --resume 恢复")
    finally:
        stop.set()
        thread.join()
        server.shutdown()
        server.server_close()
        state.close()
    if failure:
        raise RuntimeError(failure[0])
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    args.explicit_options = {arg.split("=", 1)[0] for arg in (sys.argv[1:] if argv is None else argv) if arg.startswith("--")}
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        from .odm_env import bootstrap
        info = bootstrap(args.odm_root)
        logging.getLogger().setLevel(logging.INFO)
        logging.getLogger("exifread").setLevel(logging.WARNING)
        logging.getLogger("PIL").setLevel(logging.WARNING)
        if args.selftest:
            print(json.dumps(info, ensure_ascii=False, indent=2, default=str))
            print("SELFTEST OK")
            return 0
        cfg = Config(**{k: getattr(args, k) for k in (
            "pattern", "port", "feature_type", "feature_process_size", "overlay_max_side", "backlog_policy", "max_lag_s")})
        if args.assumed_agl and args.ground_alt is not None:
            raise ValueError("--ground-alt 与 --assumed-agl 只能给一个")
        if not math.isfinite(args.assumed_agl) or args.assumed_agl < 0:
            raise ValueError("--assumed-agl 不可为负")
        if args.ground_alt is not None and not math.isfinite(args.ground_alt):
            raise ValueError("--ground-alt 必须为有限数值")
        cfg.assumed_agl_m = float(args.assumed_agl)
        if cfg.feature_process_size < 64 or cfg.overlay_max_side < 2 or cfg.max_lag_s < 0:
            raise ValueError("特征尺寸至少 64，贴图尺寸至少 2，max-lag-s 不可为负")
        return run(args, cfg)
    except Exception as exc:
        LOG.error("启动/运行失败：%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
