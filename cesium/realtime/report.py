"""Report observed timings; never counts skipped SfM as successful computation."""
import argparse
import collections
import json
from pathlib import Path
import statistics


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    index = (len(values)-1) * p
    lo = int(index)
    return values[lo] + (values[min(lo+1, len(values)-1)]-values[lo])*(index-lo)


def summarize(manifest):
    items = manifest.get("items", [])
    groups = collections.defaultdict(list)
    for item in items:
        for key, value in item.get("timing_ms", {}).items():
            if isinstance(value, (int, float)):
                groups[key + "_ms"].append(value)
        for key in ("prior_latency_s", "lag_s"):
            if key in item:
                groups[key].append(item[key])
    return dict(session=manifest.get("session"), total=len(items),
                counts=dict(collections.Counter(i.get("status") for i in items)),
                prior_within_2s=sum(i.get("prior_latency_s", float("inf")) <= 2 for i in items),
                metrics={key: dict(n=len(v), median=statistics.median(v), p95=percentile(v, .95), max=max(v)) for key, v in groups.items()})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--session", required=True)
    args = p.parse_args()
    path = Path(args.session)
    if not path.is_file():
        path = Path(__file__).resolve().parents[1] / "output/live" / args.session / "manifest.json"
    print(json.dumps(summarize(json.loads(path.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
