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
    min_overlap: float = 0.5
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
