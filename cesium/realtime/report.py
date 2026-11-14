"""Report observed timings; never counts skipped SfM as successful computation."""
import argparse
import collections
import json
import math
from pathlib import Path
import statistics

from .state import load_manifest


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    index = (len(values)-1) * p
    lo = int(index)
    return values[lo] + (values[min(lo+1, len(values)-1)]-values[lo])*(index-lo)


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def distribution(values):
    values = [value for value in values if finite_number(value)]
    if not values:
        return dict(n=0, median=None, p90=None, p95=None, max=None)
    return dict(n=len(values), median=statistics.median(values), p90=percentile(values, .90),
                p95=percentile(values, .95), max=max(values))


def seam_summary(items):
    # These are distributions of per-frame summaries, not pooled point errors.
    seams = [item["seam"] for item in items if isinstance(item.get("seam"), dict)]
    return {key: distribution(seam.get(key) for seam in seams) for key in ("median_m", "p90_m", "max_m")}


def summarize(manifest, session=None):
    items = manifest.get("items", [])
    groups = collections.defaultdict(list)
    for item in items:
        for key, value in item.get("timing_ms", {}).items():
            if finite_number(value):
                groups[key + "_ms"].append(value)
        for key in ("prior_latency_s", "lag_s"):
            if finite_number(item.get(key)):
                groups[key].append(item[key])
    aligned = [item for item in items if item.get("status") in ("pair_aligned", "pair_aligned_ref")]
    latest = max((item for item in items if finite_number(item.get("ground_alt_enu"))),
                 key=lambda item: item.get("seq", 0), default={})
    model = (session or {}).get("ground_model", {})
    samples = [value for value in model.get("samples", []) if finite_number(value)]
    ground_value = model.get("value", latest.get("ground_alt_enu"))
    spread = (1.4826 * statistics.median(abs(value - statistics.median(samples)) for value in samples)
              if len(samples) >= 2 else None)
    return dict(session=manifest.get("session"), total=len(items),
                counts=dict(collections.Counter(i.get("status") for i in items)),
                prior_within_2s=sum(finite_number(i.get("prior_latency_s")) and i["prior_latency_s"] <= 2 for i in items),
                pair_aligned_fraction=len(aligned) / len(items) if items else 0.0,
                seam=seam_summary(items), pair_aligned_seam=seam_summary(aligned),
                ground=dict(alt_enu_m=ground_value if finite_number(ground_value) else None,
                            src=model.get("src", latest.get("ground_src")),
                            sample_count=len(samples), spread_m=spread,
                            rendered_alt_enu_m=distribution(i.get("ground_alt_enu") for i in items),
                            agl_m=distribution(i.get("agl_m") for i in items)),
                metrics={key: distribution(values) for key, values in groups.items()})


def load_summary(path, session_path=None):
    path = Path(path)
    manifest = load_manifest(path if path.is_dir() else path.parent)
    if session_path is None:
        session_path = Path(__file__).resolve().parents[1] / "work" / str(manifest.get("session")) / "session.json"
    session_path = Path(session_path)
    session = json.loads(session_path.read_text(encoding="utf-8")) if session_path.is_file() else None
    return summarize(manifest, session)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--session", required=True)
    args = p.parse_args()
    path = Path(args.session)
    if not path.is_file():
        path = Path(__file__).resolve().parents[1] / "output/live" / args.session / "manifest.json"
    print(json.dumps(load_summary(path), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
