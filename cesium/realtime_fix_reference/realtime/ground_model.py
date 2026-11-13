"""Ground elevation used for the planar mosaic (reference sketch for the Codex prompt)."""
from collections import deque

import numpy as np


class GroundModel:
    """Ground height on the session ENU 'U' axis. The OpenSfM reference altitude is 0, so U ~= GPS altitude.

    Sources, strongest first:
      argument_enu             --ground-alt given by the operator (never overwritten)
      absolute_minus_relative  DJI AbsoluteAltitude - RelativeAltitude of the first image (never overwritten)
      sfm_seam                 running median of per-pair seam-closing estimates
      assumed_agl              --assumed-agl (provisional, replaced by the first sfm_seam estimate)
      None                     unknown: nothing may be rendered or excluded on the basis of a footprint
    """
    FIXED = ("argument_enu", "absolute_minus_relative")

    def __init__(self, window=25, tol_m=0.5, tol_frac=0.01, stable_pairs=5):
        self.value, self.src = None, None
        self.samples = deque(maxlen=window)
        self.tol_m, self.tol_frac, self.stable_pairs = tol_m, tol_frac, stable_pairs

    known = property(lambda self: self.value is not None)
    fixed = property(lambda self: self.src in self.FIXED)
    reliable = property(lambda self: self.fixed or (self.src == "sfm_seam" and len(self.samples) >= self.stable_pairs))

    def set_fixed(self, value, src):
        assert src in self.FIXED
        self.value, self.src = float(value), src

    def set_assumed(self, value):
        if self.value is None:
            self.value, self.src = float(value), "assumed_agl"

    def observe(self, z):
        """Feed one seam-closing estimate; the value is the running median unless a fixed source is set."""
        if z is None or not np.isfinite(z):
            return
        self.samples.append(float(z))
        if not self.fixed:
            self.value, self.src = float(np.median(self.samples)), "sfm_seam"

    def stale(self, ground_used, agl):
        """True when a tile rendered with `ground_used` should be re-projected."""
        if self.value is None:
            return False
        if ground_used is None:
            return True
        return abs(self.value - ground_used) > max(self.tol_m, self.tol_frac * abs(agl))

    def spread(self):
        if len(self.samples) < 2:
            return None
        s = np.asarray(self.samples)
        return float(1.4826 * np.median(np.abs(s - np.median(s))))

    def to_json(self):
        return dict(value=self.value, src=self.src, samples=list(self.samples))

    @classmethod
    def from_json(cls, d, **kw):
        g = cls(**kw)
        if d and d.get("src") in cls.FIXED + ("sfm_seam",) and d.get("value") is not None:
            g.value, g.src = float(d["value"]), d["src"]
            g.samples.extend(float(v) for v in d.get("samples", []))
        return g                                          # anything else (e.g. old 'gps_minus_30_assumed') => unknown
