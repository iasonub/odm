"""One DataSet, accessed exclusively from the orientation worker thread."""
import logging
import inspect
import json
import threading
import time
from pathlib import Path
import xml.etree.ElementTree as ET

import cv2
import numpy as np

from . import pair_geometry
from .ground_model import GroundModel
from .pose import Pose, Rel, R_wc_from_ypr, select_candidates

LOG = logging.getLogger(__name__)


def extract_metadata(exif_module, path, image_size_loader, name):
    """Adapt both OpenSfM EXIF APIs and one observed ShareUAV tag encoding."""
    with open(path, "rb") as stream:
        kwargs = {"name": name}
        if "default_projection_type" in inspect.signature(exif_module.extract_exif_from_file).parameters:
            kwargs["default_projection_type"] = "perspective"
        try:
            return exif_module.extract_exif_from_file(stream, image_size_loader, False, **kwargs)
        except IndexError:
            # Some ShareUAV files encode GPSAltitudeRef as ASCII NUL. exifread
            # exposes an empty string and old OpenSfM indexes values[0]. Only
            # normalize this verified zero encoding, on this parser instance.
            from PIL import Image
            with Image.open(path) as image:
                raw = image.getexif().get_ifd(34853).get(5)
            if raw not in (0, b"\x00", "\x00"):
                raise
            stream.seek(0)
            params = inspect.signature(exif_module.EXIF).parameters
            parser_kwargs = {"name": name}
            if "default_projection_type" in params:
                parser_kwargs["default_projection_type"] = "perspective"
            parser = exif_module.EXIF(stream, image_size_loader, False, **parser_kwargs)
            tag = parser.tags.get("GPS GPSAltitudeRef")
            if tag is None or len(tag.values) != 0:
                raise
            tag.values = [0]
            metadata = parser.extract_exif()
            metadata.setdefault("metadata_extensions", {})["GPSAltitudeRef"] = "normalized_ascii_nul"
            return metadata


def xmp_extensions(path):
    """Read DJI height/RTK extensions from JPEG APP1 without decoding pixels."""
    values = {}
    header = b"http://ns.adobe.com/xap/1.0/\x00"
    wanted = {"RelativeAltitude": "relative_altitude", "RtkStdLat": "latitude_std",
              "RtkStdLon": "longitude_std", "RtkStdHgt": "altitude_std"}
    with open(path, "rb") as stream:
        if stream.read(2) != b"\xff\xd8":
            return values
        while True:
            if stream.read(1) != b"\xff":
                break
            marker = stream.read(1)
            while marker == b"\xff":
                marker = stream.read(1)
            if not marker or marker in (b"\xd9", b"\xda"):
                break
            if marker == b"\x01" or 0xd0 <= marker[0] <= 0xd8:
                continue
            size = stream.read(2)
            if len(size) != 2:
                break
            length = int.from_bytes(size, "big") - 2
            if length < 0:
                break
            payload = stream.read(length)
            if len(payload) != length:
                break
            if marker != b"\xe1" or not payload.startswith(header):
                continue
            try:
                root = ET.fromstring(payload[len(header):].rstrip(b"\x00"))
            except ET.ParseError:
                continue
            for node in root.iter():
                fields = list(node.attrib.items()) + [(node.tag, node.text)]
                for key, value in fields:
                    key = key.rsplit("}", 1)[-1].rsplit(":", 1)[-1]
                    if key in wanted:
                        try:
                            value = float(value)
                            if np.isfinite(value):
                                values[wanted[key]] = value
                        except (TypeError, ValueError):
                            pass
    return values


class SkipImage(Exception):
    def __init__(self, reason, message=""):
        super().__init__(message or reason)
        self.reason = reason


class Session:
    def __init__(self, directory, cfg, ground_alt=None):
        from opensfm import dataset, exif, geometry, features_processing, matching, reconstruction, tracking, config
        self.dataset, self.exif, self.geometry = dataset, exif, geometry
        self.features_processing, self.matching = features_processing, matching
        self.reconstruction, self.tracking = reconstruction, tracking
        self.directory, self.cfg = Path(directory), cfg
        self.directory.mkdir(parents=True, exist_ok=True)
        if not str(self.directory).isascii():
            raise ValueError("OpenSfM 工作目录必须是 ASCII 路径")
        self.owner = threading.get_ident()
        self.data = None
        self.reference = None
        # Ground height on the reference ENU U axis. Unknown until a source provides it:
        # --ground-alt, DJI relative altitude, --assumed-agl (provisional) or the image pairs.
        self.ground = GroundModel(cfg.ground_window, cfg.reproject_tol_m, cfg.reproject_tol_frac,
                                  cfg.ground_stable_pairs)
        self._ground_argument = ground_alt      # geographic height from --ground-alt, converted on first ingest
        self.mount = None                       # learned camera-frame offset (Bias.dR), set by the worker
        self.priors, self.exifs, self.cameras, self.focals = {}, {}, {}, {}
        self._ba_engines = {}                   # (camera ID, pixel focal length) -> numpy window solver
        self.track_yaw_ok = {}                  # name -> prior heading really is a flight direction
        self.done = []
        self.last_errors = []
        self.options = dict(processes=1, use_exif_size=False,
                            feature_type=cfg.feature_type,
                            feature_process_size=cfg.feature_process_size,
                            feature_min_frames=cfg.feature_min_frames,
                            matcher_type="FLANN", flann_algorithm="KDTREE",
                            use_altitude_tag=True, align_method="orientation_prior",
                            align_orientation_prior="vertical", optimize_camera_parameters=False,
                            triangulation_type="ROBUST", bundle_outlier_filtering_type="AUTO",
                            local_bundle_radius=0, bundle_max_iterations=20)
        if cfg.feature_type.upper() == "ORB":
            self.options["matcher_type"] = "BRUTEFORCE"
        defaults = config.default_config()
        unknown = set(self.options) - set(defaults)
        if unknown:
            LOG.warning("忽略本机 OpenSfM 不支持的配置键：%s", ",".join(sorted(unknown)))
            self.options = {key: value for key, value in self.options.items() if key in defaults}
        # JSON is a YAML subset, avoiding any additional configuration dependency.
        (self.directory / "config.yaml").write_text(json.dumps(self.options), encoding="utf-8")

    def _check_thread(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError("OpenSfM 只能在唯一工作线程调用")

    @property
    def ground_alt(self):
        return self.ground.value

    @property
    def ground_src(self):
        return self.ground.src

    def agl(self, name):
        """Height above the CURRENT ground estimate; None while the scale is unknown."""
        if not self.ground.known:
            return None
        return float(self.priors[name].C[2] - self.ground.value)

    def footprint(self, name):
        """(agl, gx, gy): ground size along the image x / y axes; None while the scale is unknown."""
        agl = self.agl(name)
        if agl is None or agl <= 0:
            return None
        d, focal = self.exifs[name], self.focals[name]
        return agl, agl * d["width"] / focal, agl * d["height"] / focal

    def ba_engine(self, focal_px, camera=None):
        """Reuse one window per camera/resolution; callers with metadata should pass its camera ID."""
        self._check_thread()
        from .window_ba import BaEngine
        focal_px = float(focal_px)
        if not np.isfinite(focal_px) or focal_px <= 0:
            raise ValueError("平差焦距必须是正的有限数值")
        if camera is None:
            matches = {self.exifs[name]["camera"] for name, focal in getattr(self, "focals", {}).items()
                       if float(focal) == focal_px and name in getattr(self, "exifs", {})}
            if len(matches) > 1:
                raise ValueError("同焦距包含多个相机，必须显式指定 camera")
            if matches:
                camera = matches.pop()
        if not hasattr(self, "_ba_engines"):
            self._ba_engines = {}
        key = (camera, focal_px)
        if key not in self._ba_engines:
            cfg = self.cfg
            self._ba_engines[key] = BaEngine(focal_px, cfg=dict(
                sigma_px=cfg.ba_sigma_px, sigma_gps_xy=cfg.ba_sigma_gps_xy_m,
                sigma_gps_z=cfg.ba_sigma_gps_z_m, sigma_tilt_deg=cfg.ba_sigma_tilt_deg,
                max_rms_px=cfg.ba_max_rms_px, min_agl_m=cfg.min_agl_m, max_agl_m=cfg.max_agl_m),
                engine=dict(window=cfg.ba_window, max_anchors=cfg.ba_max_anchors,
                            min_shared=cfg.ba_min_shared, k1=cfg.ba_k1))
        return self._ba_engines[key]

    def _init_ground(self, g, relative, center):
        """Keep fixed sources; allow measured relative altitude to replace estimates."""
        if self.ground.fixed:
            return
        if self._ground_argument is not None:
            # CLI altitude is geographic; the intersection plane uses reference ENU U.
            self.ground.set_fixed(self.reference.to_topocentric(
                self.reference.lat, self.reference.lon, self._ground_argument)[2], "argument_enu")
        elif relative is not None and np.isfinite(relative) and relative > 0:
            self.ground.set_fixed(self.reference.to_topocentric(
                g["latitude"], g["longitude"], g["altitude"] - relative)[2], "absolute_minus_relative")
        elif self.cfg.assumed_agl_m > 0:
            self.ground.set_assumed(center[2] - self.cfg.assumed_agl_m)
        # Otherwise the ground stays unknown until an image pair provides it. Never invent a height.

    def ingest(self, path, capture_time=0):
        self._check_thread()
        path = Path(path).resolve()
        name = path.name
        listing = self.directory / "image_list.txt"
        entries = listing.read_text(encoding="utf-8").splitlines() if listing.exists() else []
        if str(path) not in entries:
            with listing.open("a", encoding="utf-8") as fp:
                fp.write(str(path) + "\n")
        if self.data is None:
            self.data = self.dataset.DataSet(str(self.directory))
        else:
            self.data.load_image_list()
        try:
            d = extract_metadata(self.exif, path, lambda: self.data.image_size(name), name)
        except KeyError as exc:
            raise SkipImage("no_altitude", str(exc)) from exc
        g = d.get("gps", {})
        for key, value in xmp_extensions(path).items():
            target = d if key == "relative_altitude" else g
            if key not in target:
                target[key] = value
                d.setdefault("metadata_extensions", {})[key] = "dji_xmp"
        if "latitude" not in g or "longitude" not in g:
            raise SkipImage("no_gps")
        if "altitude" not in g:
            raise SkipImage("no_altitude")
        if not all(np.isfinite(g[k]) for k in ("latitude", "longitude", "altitude")):
            raise SkipImage("no_gps", "GPS 包含非有限值")
        if not (-90 <= g["latitude"] <= 90 and -180 <= g["longitude"] <= 180):
            raise SkipImage("no_gps", "GPS 经纬度越界")
        if d.get("orientation", 1) != 1:
            raise SkipImage("orientation", "不支持 EXIF Orientation != 1")
        g.setdefault("dop", self.cfg.gps_accuracy_m)
        d["camera"] = self.exif.camera_id(d)
        self.data.save_exif(name, d)
        try:
            cams = self.data.load_camera_models()
        except FileNotFoundError:
            cams = {}
        if d["camera"] not in cams:
            cams[d["camera"]] = self.exif.camera_from_exif_metadata(d, self.data)
            self.data.save_camera_models(cams)
        self.cameras = cams
        if self.reference is None:
            self.data.init_reference()
            self.reference = self.data.load_reference()
        center = np.asarray(self.reference.to_topocentric(g["latitude"], g["longitude"], g["altitude"]))
        self._init_ground(g, d.get("relative_altitude"), center)
        shot_time = capture_time or d.get("capture_time") or time.time()
        if "opk" in d:
            opk = d["opk"]
            rotation = self.geometry.rotation_from_opk(*np.radians([opk[k] for k in ("omega", "phi", "kappa")]))
            src = "opk"
        else:
            yaw, track = 0.0, False
            if self.priors:
                previous = min(self.priors.values(), key=lambda p: abs(p.capture_time - shot_time))
                movement = center[:2] - previous.C[:2]
                if shot_time < previous.capture_time:
                    movement = -movement
                if np.linalg.norm(movement) > 0.1:
                    yaw = np.degrees(np.arctan2(movement[0], movement[1]))
                    # Across a strip change the "movement" is the jump between strips, not a heading.
                    track = abs(previous.capture_time - shot_time) <= self.cfg.strip_gap_s
                else:
                    from .pose import ypr_from_R_wc
                    yaw = ypr_from_R_wc(previous.R)[0]
            rotation, src = R_wc_from_ypr(yaw, -90, 0), "nadir_assumed"
            self.track_yaw_ok[name] = track
        camera = cams[d["camera"]]
        if camera.projection_type not in ("perspective", "brown", "radial", "simple_radial"):
            raise SkipImage("camera", "足迹暂不支持 " + camera.projection_type)
        focal = float(camera.get_K_in_pixel_coordinates(d["width"], d["height"])[0, 0])
        height = float(center[2] - self.ground.value) if self.ground.known else 0.0   # 0 = unknown
        # OpenSfM stores DJI RTK coordinate standard deviations in metres.
        # Use the largest valid component rather than the generic DOP fallback.
        stds = []
        for key, value in g.items():
            if key.endswith("_std"):
                try:
                    value = float(value)
                    if np.isfinite(value) and value > 0:
                        stds.append(value)
                except (TypeError, ValueError):
                    pass
        gps_accuracy = max(stds) if stds else float(g.get("dop", self.cfg.gps_accuracy_m))
        if not np.isfinite(gps_accuracy) or gps_accuracy <= 0:
            gps_accuracy = self.cfg.gps_accuracy_m
        prior = Pose(center, rotation, height, height * min(d["width"], d["height"]) / focal,
                     shot_time, src, gps_accuracy)
        self.priors[name], self.exifs[name], self.focals[name] = prior, d, focal
        return name, d, prior, focal

    def _georeference_pair(self, rel, ref, name, p1, p2, cam1, cam2, inliers, ri=None, ni=None):
        """Scale, ground height and absolute attitude of one pair (see pair_geometry.py)."""
        index = np.asarray(inliers, dtype=np.int64).reshape(-1)
        rel.i_ref, rel.i_new = None, None
        if rel.R is None or len(index) < self.cfg.min_rel_inliers:
            index = np.arange(len(p1))          # two-view solver failed: the plane-induced candidates use all matches
        elif ri is not None and ni is not None:
            rel.i_ref = np.asarray(ri, dtype=np.int64)[index].copy()
            rel.i_new = np.asarray(ni, dtype=np.int64)[index].copy()
        rel.b_ref = np.asarray(cam1.pixel_bearing_many(p1[index]), dtype=float)
        rel.b_new = np.asarray(cam2.pixel_bearing_many(p2[index]), dtype=float)
        prior_ref, prior_new = self.priors[ref], self.priors[name]
        R_ref, R_new = prior_ref.R, prior_new.R
        if self.mount is not None:              # priors corrected by the learned mount offset
            R_ref, R_new = self.mount @ R_ref, self.mount @ R_new
        attitude = prior_ref.src == "opk" and prior_new.src == "opk"
        options = {key: getattr(self.cfg, key) for key in (
            "gps_rel_accuracy_m", "min_pair_baseline_m", "max_pair_scale_sigma", "min_parallax_deg",
            "min_agl_m", "max_agl_m")}
        geom = pair_geometry.estimate_pair_geometry(
            rel.b_ref, rel.b_new, rel.R, rel.t, prior_ref.C, prior_new.C, options,
            up_ref_prior=R_ref @ np.array([0.0, 0.0, 1.0]) if attitude else None,
            R_rel_expected=R_new @ R_ref.T)
        if not geom["ok"]:
            self.last_errors.append(f"pair {ref}: {geom['reason']}")
            geom = pair_geometry.similarity_geometry(rel.b_ref, rel.b_new, prior_ref.C, prior_new.C, options)
        rel.geom = geom
        if geom["ok"]:
            if geom["solver"] == "homography":  # ODM's two-view answer was not admissible on this flat scene
                rel.R, rel.t, rel.method = geom["R_rel"], geom["t_rel"], "homography"

    def orient(self, name, yaw_hint=None, max_candidates=None):
        """yaw_hint: image-up azimuth of a georeferenced neighbour (or None). max_candidates: limit the
        references (1 = nearest capture time only) when the worker is behind; also skips the window."""
        self._check_thread()
        timing = {}
        self.last_errors = []
        start = time.perf_counter()
        if not self.data.features_exist(name):
            self.features_processing.run_features_processing(self.data, [name], False)
        timing["features"] = (time.perf_counter() - start) * 1000
        candidates = select_candidates(name, self.done, self.priors, self.cfg,
                                       footprint=self.footprint(name), yaw_deg=yaw_hint)
        if max_candidates:
            candidates = candidates[:max_candidates]
        rels, win = [], None
        if candidates:
            start = time.perf_counter()
            pairs = self.matching.match_images_with_pairs(self.data, {}, self.exifs, [(name, n) for n in candidates])
            self.matching.save_matches(self.data, [name], pairs)
            timing["match"] = (time.perf_counter() - start) * 1000
            start = time.perf_counter()
            config = self.data.config
            for (a, b), matches in pairs.items():
                if len(matches) < config["robust_matching_min_match"]:
                    continue
                ref = b if a == name else a
                try:
                    matches = np.asarray(matches, dtype=np.int64)
                    ni, ri = (matches[:, 0], matches[:, 1]) if a == name else (matches[:, 1], matches[:, 0])
                    p1 = self.data.load_features(ref).points[ri, :2]
                    p2 = self.data.load_features(name).points[ni, :2]
                    cam1 = self.cameras[self.exifs[ref]["camera"]]
                    cam2 = self.cameras[self.exifs[name]["camera"]]
                    baseline = float(np.linalg.norm(self.priors[ref].C[:2] - self.priors[name].C[:2]))
                    agl = self.agl(name)
                    # B/H needs a height. While the scale is unknown decide on the metric baseline alone.
                    general = baseline >= self.cfg.min_pair_baseline_m and (
                        agl is None or baseline / max(agl, 1e-6) >= self.cfg.bh_min_rel)
                    if general:
                        R, t, inliers, report = self.reconstruction.two_view_reconstruction_general(
                            p1, p2, cam1, cam2, config["five_point_algo_threshold"],
                            config["five_point_refine_rec_iterations"], config.get("five_point_reversal_check", False),
                            config.get("five_point_reversal_ratio", .95))
                        method = report.get("method", "failed") if R is not None else "failed"
                    else:
                        R, inliers = self.reconstruction.two_view_reconstruction_rotation_only(
                            p1, p2, cam1, cam2, config["five_point_algo_threshold"])
                        t, method = None, "rotation_only"
                    diagnostic = None
                    if R is not None:
                        expected = self.priors[name].R @ self.priors[ref].R.T
                        residual = cv2.Rodrigues(np.asarray(R))[0] @ expected.T
                        diagnostic = float(np.degrees(np.arccos(np.clip((np.trace(residual)-1)/2, -1, 1))))
                    rel = Rel(ref, len(matches), len(inliers), method, R, t, diagnostic,
                              chain=(ref == candidates[0] and abs(self.priors[ref].capture_time
                                     - self.priors[name].capture_time) <= self.cfg.strip_gap_s))
                    if general:
                        self._georeference_pair(rel, ref, name, p1, p2, cam1, cam2, inliers, ri, ni)
                    rels.append(rel)
                except Exception as exc:
                    message = f"relative {ref}: {exc}"
                    self.last_errors.append(message)
                    LOG.warning("相对定向失败，继续其他参考帧：%s", message)
            timing["relative"] = (time.perf_counter() - start) * 1000
            window = [name] + candidates[:self.cfg.window_size - 1]
            span = max(np.linalg.norm(self.priors[n].C[:2] - self.priors[m].C[:2]) for n in window for m in window)
            # A two-image window adds nothing to the pair solution above, and OpenSfM only bootstraps from
            # pairs where >= 30 % of the matches are NOT explained by a pure rotation; narrow lenses over
            # flat ground never pass that test. Without attitude metadata its alignment also assumes a
            # perfectly nadir camera, which would disagree with the pair-based tiles.
            attitude = self.priors[name].src == "opk"
            if (not max_candidates and len(window) >= self.cfg.window_min_shots
                    and (attitude or self.cfg.window_without_attitude) and span >= 1.0
                    and any(r.method in ("5_point", "plane_based") and r.n_inl >= self.cfg.min_rel_inliers for r in rels)):
                start = time.perf_counter()
                try:
                    loaded = self.tracking.load_features(self.data, window)
                    if len(loaded) not in (4, 5):
                        raise RuntimeError("不支持 tracking.load_features 返回值长度：" + str(len(loaded)))
                    feats, colors, segs, instances = loaded[:4]
                    depths = loaded[4] if len(loaded) == 5 else {}
                    args = [feats, colors, segs, instances,
                            dict(self.tracking.load_matches(self.data, window)), config["min_track_length"]]
                    params = list(inspect.signature(self.tracking.create_tracks_manager).parameters.values())
                    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
                    if len(positional) >= 7 or any(p.kind == p.VAR_POSITIONAL for p in params):
                        args.append(depths)
                    tm = self.tracking.create_tracks_manager(*args)
                    _, recs = self.reconstruction.incremental_reconstruction(self.data, tm)
                    recs = [r for r in recs if name in r.shots and len(r.shots) >= 2]
                    if recs:
                        rec = max(recs, key=lambda r: len(r.shots))
                        p = rec.shots[name].pose
                        win = dict(C=np.asarray(p.get_origin()), R_wc=np.asarray(p.get_rotation_matrix()), n=len(rec.shots))
                except Exception as exc:
                    message = f"window: {exc}"
                    self.last_errors.append(message)
                    LOG.warning("窗口重建失败，保留相对定向结果：%s", message)
                timing["window"] = (time.perf_counter() - start) * 1000
        if name not in self.done:
            self.done.append(name)
        if len(self.done) % 50 == 0:
            self.matching.clear_cache()
        return win, rels, timing
