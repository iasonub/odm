"""Replay JPEG arrivals, optionally in shuffled order or partial chunks."""
import argparse
import fnmatch
from pathlib import Path
import random
import shutil
import time


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", required=True, type=Path)
    parser.add_argument("--dst", required=True, type=Path)
    parser.add_argument("--rate", type=float, default=1.0, help="images per second")
    parser.add_argument("--pattern", default="*.JPG", help="default accepts JPG and JPEG, case insensitive")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--shuffle", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--slow-write", action="store_true")
    parser.add_argument("--chunk-delay", type=float, default=0.2)
    parser.add_argument("--chunk-size", type=int, default=65536)
    args = parser.parse_args(argv)
    if args.rate <= 0 or args.chunk_size <= 0 or args.chunk_delay < 0:
        parser.error("rate/chunk-size must be positive; chunk-delay cannot be negative")
    if not args.src.is_dir():
        parser.error("src directory does not exist")
    if args.src.resolve() == args.dst.resolve():
        parser.error("src and dst must be different directories")
    patterns = [args.pattern.upper()]
    if patterns[0] in ("*.JPG", "*.JPEG"):
        patterns = ["*.JPG", "*.JPEG"]
    paths = sorted(p for p in args.src.iterdir() if p.is_file() and
                   any(fnmatch.fnmatchcase(p.name.upper(), pattern) for pattern in patterns))
    if args.shuffle:
        random.Random(args.seed).shuffle(paths)
    if args.limit:
        paths = paths[:args.limit]
    if not paths:
        parser.error("no matching images")
    args.dst.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic()
    for index, path in enumerate(paths):
        time.sleep(max(0, deadline - time.monotonic()))
        target = args.dst / path.name
        if args.slow_write:
            with path.open("rb") as source, target.open("wb") as output:
                while True:
                    chunk = source.read(args.chunk_size)
                    if not chunk:
                        break
                    output.write(chunk)
                    output.flush()
                    time.sleep(args.chunk_delay)
        else:
            shutil.copyfile(str(path), str(target))
        print("{}/{} {}".format(index + 1, len(paths), path.name), flush=True)
        deadline += 1 / args.rate
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
