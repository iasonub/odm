"""Run in ODM Python; each feature configuration uses a separate cache."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from realtime.config import Config
from realtime.odm_env import bootstrap
from realtime.report import percentile


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--odm-root")
    p.add_argument("--src", required=True)
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--sizes", default="1024,1600,2048")
    p.add_argument("--types", default="HAHOG,SIFT,ORB,AKAZE")
    p.add_argument("--output", default="docs/feature_benchmark.json")
    args = p.parse_args()
    bootstrap(args.odm_root)
    from realtime.osfm_session import Session
    import statistics
    files = sorted(f for f in Path(args.src).iterdir() if f.suffix.lower() in (".jpg", ".jpeg"))[:args.count]
    root = Path(__file__).resolve().parents[1] / ".test-artifacts" / ("features_" + str(int(time.time())))
    results = []
    for kind in args.types.split(","):
        for size in map(int, args.sizes.split(",")):
            folder = root / (kind + "_" + str(size))
            folder.mkdir(parents=True)
            cfg = Config(feature_type=kind, feature_process_size=size)
            session = Session(folder / "opensfm", cfg)
            values, counts, error = [], [], None
            for index, source in enumerate(files):
                dest = folder / ("image_%04d.JPG" % index)
                shutil.copyfile(str(source), str(dest))
                try:
                    name, _, _, _ = session.ingest(dest)
                    start = time.perf_counter()
                    session.features_processing.run_features_processing(session.data, [name], False)
                    values.append(time.perf_counter() - start)
                    counts.append(len(session.data.load_features(name).points))
                except Exception as exc:
                    error = repr(exc)
                    break
            row = dict(feature_type=kind, size=size, samples_s=values, feature_counts=counts, error=error,
                       median_s=statistics.median(values) if values else None,
                       p95_s=percentile(values, .95))
            results.append(row)
            print(json.dumps(row), flush=True)
            target = Path(args.output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(results, indent=2), encoding="utf-8")
            session.matching.clear_cache()


if __name__ == "__main__":
    main()
