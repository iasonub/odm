from dataclasses import dataclass


@dataclass
class Config:
    pattern: str = "*.JP*G"
    poll_interval_s: float = 0.5
    stable_polls: int = 2
    write_timeout_s: float = 30.0
    gps_accuracy_m: float = 3.0
    feature_type: str = "AKAZE"
    feature_process_size: int = 1600
    feature_min_frames: int = 4000
    k_candidates: int = 5
    window_size: int = 6
    bh_min: float = 0.2
    bh_target: float = 0.3
    bh_max: float = 0.5
    bh_min_rel: float = 0.12
    min_overlap: float = 0.2          # AREA overlap of the two footprints (was 0.5 of the short side)
    strip_gap_s: float = 20.0
    search_last_n: int = 300
    min_rel_inliers: int = 30
    max_dyaw_deg: float = 20.0
    max_tilt_deg: float = 10.0
    bias_max_age_s: float = 30.0
    min_agl_m: float = 5.0
    min_ray_depression_deg: float = 10.0
    max_range_factor: float = 6.0
    overlay_max_side: int = 1536
    backlog_policy: str = "latest"
    max_lag_s: float = 5.0
    publish_prior_first: bool = True
    port: int = 8080
    # --- scale / ground height -----------------------------------------------------------------
    assumed_agl_m: float = 0.0        # optional planned flight height; 0 = make no assumption
    ground_window: int = 25           # running median over this many pair estimates
    ground_stable_pairs: int = 5     # pairs before the estimate counts as settled
    reproject_tol_m: float = 0.5      # re-render a tile when the ground moved by more than
    reproject_tol_frac: float = 0.01  # max(reproject_tol_m, reproject_tol_frac * AGL)
    reproject_last_n: int = 60        # only the newest unsettled tiles are re-rendered when the ground moves
    max_reproject_per_cycle: int = 3
    # --- pair geometry (relative orientation + two GPS fixes) ----------------------------------
    gps_rel_accuracy_m: float = 0.5   # frame-to-frame GPS noise, not the absolute accuracy
    min_pair_baseline_m: float = 5.0
    max_pair_scale_sigma: float = 0.08
    min_parallax_deg: float = 2.0
    max_abs_tilt_deg: float = 25.0
    max_agl_m: float = 3000.0
    unknown_scale_max_dist_m: float = 400.0
    # --- window reconstruction -----------------------------------------------------------------
    backlog_skip_factor: float = 3.0  # lag > factor * max_lag_s: no matching at all; in between: previous frame only
    window_min_shots: int = 3
    window_without_attitude: bool = False
    ba_enabled: bool = True
    ba_window: int = 8
    ba_max_anchors: int = 8
    ba_min_shared: int = 15
    ba_sigma_px: float = 1.5
    ba_sigma_gps_xy_m: float = 1.0
    ba_sigma_gps_z_m: float = 2.0
    ba_sigma_tilt_deg: float = 5.0
    ba_k1: float = 0.0
    ba_max_rms_px: float = 4.0
    ba_redraw_tol_m: float = 0.5      # re-draw a tile when the adjustment moves its footprint by more than this
    ba_with_attitude: bool = False    # cameras with OPK metadata keep the existing path
    state_compact_interval_s: float = 5.0
