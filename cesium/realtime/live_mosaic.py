"""Run from an activated ODM environment: python -m realtime.live_mosaic."""
import argparse
import copy
from collections import deque
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import queue
import re
import threading
import time
import traceback

from .config import Config

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger(__name__)


def parser():
    p = argparse.ArgumentParser(description="逐张 OpenSfM 定向及 Cesium 实时贴图")
    p.add_argument("--odm-root")
    p.add_argument("--watch", default=str(ROOT.parent / "incoming"))
    p.add_argument("--ground-alt", type=float)
    p.add_argument("--session")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--pattern", default=Config.pattern)
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--feature-type", default="HAHOG")
    p.add_argument("--feature-process-size", type=int, default=1024)
    p.add_argument("--overlay-max-side", type=int, default=1536)
    p.add_argument("--backlog-policy", choices=("all", "latest"), default="latest")
    p.add_argument("--max-lag-s", type=float, default=5.0)
    p.add_argument("--exit-when-idle", type=float, default=0, help="测试用：队列清空且目录稳定 N 秒后退出")
    return p


def run(args, cfg):
    import numpy as np
    from .footprint import footprint_enu, warp_to_geographic, read_image, write_png, FootprintError
    from .pose import Pose, ypr_from_R_wc, pose_delta, decide, update_bias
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
    state = State(session_id, output, resume=args.resume)
    for sub in ("overlays", "kml"):
        (output / sub).mkdir(exist_ok=True)
    (work / "images").mkdir(parents=True, exist_ok=True)
    options_path = work / "session.json"
    original = {}
    if args.resume and options_path.exists():
        original = json.loads(options_path.read_text(encoding="utf-8"))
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
            if args.resume and original.get("ground_alt_enu") is not None:
                sfm.ground_alt = original["ground_alt_enu"]
                sfm.ground_src = original["ground_src"]
            corrected, bias = {}, None
            # Reload prior/corrected poses and cached features in the same worker.
            for saved in sorted(state.snapshot_since(0)["items"], key=lambda r: r.get("capture_time", 0)):
                path = work / "images" / (saved["id"] + ".JPG")
                if not saved.get("complete") or not path.exists() or not saved.get("pose_prior"):
                    continue
                name, _, prior, _ = sfm.ingest(path, saved.get("capture_time", 0))
                if sfm.data.features_exist(name):
                    sfm.done.append(name)
                pose = saved.get("pose", {})
                corrected[name] = Pose(pose.get("C", prior.C), pose.get("R_wc", prior.R), prior.H)
            jobs = deque()
            ready.set()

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
                record.update(png="/output/live/" + session_id + "/overlays/" + filename,
                              rect=list(rectangle), tile_size=list(size),
                              quad=[[float(ll[k][1]), float(ll[k][0])] for k in ("ll", "lr", "ur", "ul")],
                              pose=pose_record(prior, C, R), delta=pose_delta(prior, C, R))
                w, s, e, n = rectangle
                write_kml(output / "kml" / (record["id"] + ".kml"), record["id"],
                          "../overlays/" + filename,
                          {"ll": (w, s), "lr": (e, s), "ur": (e, n), "ul": (w, n)},
                          {"rotation_deg": 0, "image_size": str(size[0]) + "x" + str(size[1])}, mode="box")
                record["kml"] = "/output/live/" + session_id + "/kml/" + record["id"] + ".kml"
                record["timing_ms"]["warp"] = (time.perf_counter() - start) * 1000

            while not stop.is_set() or not incoming.empty() or jobs:
                # Publish all newly arrived priors before another orientation job.
                if not incoming.empty():
                    event = incoming.get()
                    record = dict(id=event.id, rev=0, status="prior", source_key=event.source_key,
                                  fingerprint=event.fingerprint, replaces=event.replaces,
                                  capture_time=event.capture_time, arrival_time=event.arrival_time,
                                  timing_ms={}, rel=[], msg="", complete=False)
                    state.set_runtime(busy=True, queue_length=incoming.qsize()+len(jobs))
                    try:
                        if event.error:
                            raise SkipImage(event.error)
                        path = copy_event(event, work / "images")
                        name, d, prior, focal = sfm.ingest(path, event.capture_time)
                        if not original.get("ground_src"):
                            original.update(ground_alt=args.ground_alt, ground_alt_enu=sfm.ground_alt,
                                            ground_src=sfm.ground_src, config=asdict(cfg))
                            temporary = options_path.with_suffix(".tmp")
                            temporary.write_text(json.dumps(original, indent=2), encoding="utf-8")
                            os.replace(str(temporary), str(options_path))
                        record["pose_prior"] = pose_record(prior, prior.C, prior.R)
                        record.update(ground_src=sfm.ground_src, ground_alt_enu=sfm.ground_alt)
                        if prior.src == "nadir_assumed":
                            record["msg"] = "无云台姿态，按垂直向下及 GPS 航向假设"
                        if sfm.ground_src == "gps_minus_30_assumed":
                            record["msg"] += "；无相对高度，假设航高 30 m"
                        render(record, name, prior, prior.C, prior.R, focal, path)
                        record["prior_latency_s"] = time.time() - event.arrival_time
                        record["lag_s"] = record["prior_latency_s"]
                        state.publish(record)
                        corrected[name] = prior
                        jobs.append((record, name, prior, focal, path))
                    except Exception as exc:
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
                        lag = time.time() - record["arrival_time"]
                        if cfg.backlog_policy == "latest" and lag > cfg.max_lag_s:
                            status, C, R = "prior_backlog", prior.C, prior.R
                        else:
                            win, rels, timings = sfm.orient(name)
                            record["timing_ms"].update(timings)
                            if sfm.last_errors:
                                record["msg"] += "; " + "; ".join(sfm.last_errors)
                            record["rel"] = [dict(ref=r.ref, n_matches=r.n_matches, n_inl=r.n_inl, method=r.method, angle_deg=r.angle_deg) for r in rels]
                            status, C, R = decide(prior, win, rels, bias, corrected, cfg, priors=sfm.priors)
                            if win and status != "sfm_window":
                                record["msg"] += "；窗口解超出门限，已降级"
                        record.update(status=status, rev=1, complete=True)
                        if status in ("sfm_window", "relative_chain", "rotation_only", "prior_bias"):
                            render(record, name, prior, C, R, focal, path)
                        if status in ("sfm_window", "relative_chain"):
                            bias = update_bias(bias, prior, C, R)
                        corrected[name] = Pose(C, R, prior.H, prior.Gs, prior.capture_time, prior.src)
                    except Exception as exc:
                        timings = record["timing_ms"]
                        record = prior_record
                        record["timing_ms"].update(timings)
                        record.update(status="prior", rev=1, complete=True, msg=record["msg"] + "; SfM: " + str(exc))
                        LOG.exception("SfM 失败，保留先验 %s", name)
                    record["timing_ms"]["sfm_total"] = (time.perf_counter() - start) * 1000
                    record["lag_s"] = time.time() - record["arrival_time"]
                    state.publish(record)
                    # Only remove an old PNG after its replacement is published.
                    if record.get("png", "").endswith("_r1.png"):
                        (output / "overlays" / (record["id"] + "_r0.png")).unlink(missing_ok=True)
                    LOG.info("%s %s lag=%.2fs", record["id"], record["status"], record["lag_s"])
                else:
                    state.set_runtime(busy=False, queue_length=0)
                    stop.wait(.05)
            sfm.matching.clear_cache()
        except BaseException:
            failure.append(traceback.format_exc())
            ready.set()
            stop.set()

    thread = threading.Thread(target=worker, name="opensfm-worker")
    thread.start()
    ready.wait()
    if failure:
        server.server_close()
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
    if failure:
        raise RuntimeError(failure[0])
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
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
        if cfg.feature_process_size < 64 or cfg.overlay_max_side < 2 or cfg.max_lag_s < 0:
            raise ValueError("特征尺寸至少 64，贴图尺寸至少 2，max-lag-s 不可为负")
        return run(args, cfg)
    except Exception as exc:
        LOG.error("启动/运行失败：%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
