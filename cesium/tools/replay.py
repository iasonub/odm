"""Replay JPEG arrivals, optionally in shuffled order or partial chunks."""
import argparse
import fnmatch
import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from realtime.state import load_manifest


def live_status(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:{}/api/status".format(port), timeout=1) as response:
            return json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        return None


def wait_ready(process, session, port, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("live worker exited before startup: {}".format(process.returncode))
        status = live_status(port)
        if status and status.get("session") == session:
            return
        time.sleep(.2)
    raise TimeoutError("live worker did not start within {} seconds".format(timeout))


def wait_complete(session, paths, port, timeout):
    manifest_path = ROOT / "output/live" / session / "manifest.json"
    expected = {str(path.resolve()).lower() for path in paths}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            manifest = load_manifest(manifest_path.parent)
            completed = {str(Path(item["source_key"]).resolve()).lower()
                         for item in manifest.get("items", []) if item.get("source_key") and item.get("complete", True)}
            status = live_status(port)
            if (expected <= completed and status and status.get("session") == session
                    and not status.get("busy") and not status.get("queue_length")
                    and not status.get("pending_files")):
                return manifest_path
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    raise TimeoutError("session {} did not finish within {} seconds".format(session, timeout))


def print_summary(manifest_path):
    # Keep direct `python tools/replay.py` working without changing PYTHONPATH.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from realtime.report import load_summary
    summary = load_summary(manifest_path)
    # Includes ba.acceptance_rate (attempted solves) and ba_window_fraction (final frame states).
    print(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False))
    return summary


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
    parser.add_argument("--run-live", action="store_true",
                        help="start a new live worker using this Python (requires activated ODM environment)")
    parser.add_argument("--session", help="with --run-live: new session; otherwise wait for this running session and print its report")
    height = parser.add_mutually_exclusive_group()
    height.add_argument("--assumed-agl", type=float, help="pass provisional AGL to --run-live; never inferred automatically")
    height.add_argument("--ground-alt", type=float, help="pass fixed ground elevation to --run-live")
    parser.add_argument("--port", type=int, default=8080, help="live worker HTTP port (default 8080)")
    parser.add_argument("--odm-root", help="ODM installation passed to --run-live")
    parser.add_argument("--wait-timeout", type=float, default=600, help="maximum startup/drain wait in seconds")
    args = parser.parse_args(argv)
    if not math.isfinite(args.rate) or args.rate <= 0 or args.chunk_size <= 0 or not math.isfinite(args.chunk_delay) or args.chunk_delay < 0:
        parser.error("rate/chunk-size must be positive; chunk-delay cannot be negative")
    if not math.isfinite(args.wait_timeout) or args.wait_timeout <= 0:
        parser.error("wait-timeout must be positive and finite")
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if args.assumed_agl is not None and (not math.isfinite(args.assumed_agl) or args.assumed_agl < 0):
        parser.error("assumed-agl must be nonnegative and finite")
    if args.ground_alt is not None and not math.isfinite(args.ground_alt):
        parser.error("ground-alt must be finite")
    if args.run_live and not args.session:
        parser.error("--run-live requires a new --session name")
    if not args.run_live and (args.assumed_agl is not None or args.ground_alt is not None or args.odm_root):
        parser.error("--assumed-agl/--ground-alt/--odm-root require --run-live; a running worker's parameters cannot be changed")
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
    process = None
    try:
        if args.run_live:
            command = [sys.executable, "-m", "realtime.live_mosaic", "--watch", str(args.dst.resolve()),
                       "--session", args.session, "--port", str(args.port),
                       "--exit-when-idle", str(max(3.0, 2 / args.rate))]
            for key in ("assumed_agl", "ground_alt", "odm_root"):
                value = getattr(args, key)
                if value is not None:
                    command += ["--" + key.replace("_", "-"), str(value)]
            process = subprocess.Popen(command, cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            wait_ready(process, args.session, args.port, args.wait_timeout)
        deadline = time.monotonic()
        for index, path in enumerate(paths):
            if process is not None and process.poll() is not None:
                raise RuntimeError("live worker exited during replay: {}".format(process.returncode))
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
        if process is not None:
            code = process.wait(timeout=args.wait_timeout)
            if code:
                raise RuntimeError("live worker failed: {}".format(code))
            print_summary(ROOT / "output/live" / args.session / "manifest.json")
        elif args.session:
            print_summary(wait_complete(args.session, [args.dst / path.name for path in paths], args.port, args.wait_timeout))
        else:
            print("Replay finished: {} images copied; no --session supplied, processing statistics not requested.".format(len(paths)))
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
