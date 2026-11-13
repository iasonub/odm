"""Poll JPEG files without exposing partially written input to OpenSfM."""
from dataclasses import dataclass
import datetime
import fnmatch
import hashlib
import os
from pathlib import Path
import re
import shutil
import time


def fingerprint(path):
    stat = Path(path).stat()
    with open(path, "rb") as stream:
        digest = hashlib.sha1(stream.read(1024 * 1024)).hexdigest()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha1": digest}


def _decodable(path):
    import cv2
    import numpy as np
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_REDUCED_COLOR_8) is not None


def check_complete(path, cache, cfg, now=None):
    now = time.monotonic() if now is None else now
    path = Path(path)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return "gone"
    except PermissionError:
        return "wait"
    key = (stat.st_size, stat.st_mtime_ns)
    entry = cache.get(path)
    if entry is None:
        entry = {"key": key, "polls": 1, "started": now}
        cache[path] = entry
    elif entry["key"] == key:
        entry["polls"] += 1
    else:
        entry["key"], entry["polls"] = key, 1
    if now - entry["started"] > getattr(cfg, "write_timeout_s", 30):
        return "timeout"
    if not stat.st_size or entry["polls"] < getattr(cfg, "stable_polls", 2):
        return "wait"
    try:
        with path.open("rb") as stream:
            if stream.read(2) != b"\xff\xd8":
                return "not_image"
            stream.seek(max(0, stat.st_size - 1024))
            if b"\xff\xd9" not in stream.read():
                return "wait"
        return "ok" if _decodable(path) else "wait"
    except (PermissionError, OSError):
        return "wait"


def capture_time(path):
    try:
        from PIL import Image
        with Image.open(path) as image:
            exif = image.getexif()
            value = exif.get(36867) or exif.get(306)
            if not value and hasattr(exif, "get_ifd"):
                value = exif.get_ifd(34665).get(36867)
            if value:
                return datetime.datetime.strptime(value, "%Y:%m:%d %H:%M:%S").timestamp()
    except (ImportError, OSError, ValueError, AttributeError, TypeError):
        pass
    return path.stat().st_mtime


@dataclass
class ImageEvent:
    id: str
    path: Path
    source_key: str
    fingerprint: dict
    replaces: str = None
    capture_time: float = 0.0
    arrival_time: float = 0.0
    error: str = None


class Watcher:
    def __init__(self, directory, cfg, state=None):
        self.directory, self.cfg = Path(directory), cfg
        self.directory.mkdir(parents=True, exist_ok=True)
        self._cache = {}
        self._seen = {}
        self._records = state.source_records() if state else {}
        self._ids = {r["id"] for r in self._records.values()}
        if state:
            self._ids.update(i["id"] for i in state.snapshot_since(0)["items"])
        self._arrivals = {}
        self._pending_marks = {}
        self._versions = {}
        for key, record in self._records.items():
            if record.get("complete", True):
                self._seen[key] = record["fingerprint"]

    @property
    def pending_count(self):
        return len(self._cache)

    def mark_seen(self, source_key, mark):
        """Claim an unchanged source already queued from its saved work copy.

        Call during startup before scan() begins. A later overwrite still has a
        different fingerprint and will be emitted as a new version.
        """
        if source_key and mark:
            self._seen[source_key] = dict(mark)

    def _accept(self, path):
        if not path.is_file() or path.name.startswith((".", "~")):
            return False
        if path.suffix.lower() not in (".jpg", ".jpeg"):
            return False
        pattern = getattr(self.cfg, "pattern", "*.JPG")
        patterns = pattern if isinstance(pattern, (list, tuple)) else [pattern]
        # The supplied sample images have no DJI suffix; default accepts both JPEG extensions.
        if str(pattern).upper() in ("*.JPG", "*.JPEG"):
            patterns = ["*.JPG", "*.JPEG"]
        return any(fnmatch.fnmatchcase(path.name.upper(), p.upper()) for p in patterns)

    def _allocate(self, path, key, mark):
        previous = self._records.get(key)
        if previous and previous["fingerprint"] == mark and not previous.get("complete", True):
            return previous["id"], None
        base = re.sub(r"[^A-Za-z0-9_-]", "_", path.stem).strip("_") or "image"
        if not path.stem.isascii():
            base += "_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
        old_id = previous["id"] if previous else None
        if old_id:
            base = re.sub(r"__v\d+$", "", old_id)
            number = 2
            candidate = base + "__v2"
            while candidate in self._ids:
                number += 1
                candidate = base + "__v" + str(number)
        else:
            number, candidate = 1, base
            while candidate in self._ids:
                number += 1
                candidate = base + "__d" + str(number)
        self._ids.add(candidate)
        return candidate, old_id

    def scan(self):
        events = []
        for path in list(self._cache):
            if path.exists():
                continue
            key = str(path.resolve())
            mark = self._pending_marks.pop(key, None)
            self._cache.pop(path, None)
            if mark is not None:
                identifier, replaces = self._allocate(path, key, mark)
                events.append(ImageEvent(identifier, path, key, mark, replaces,
                                         self._arrivals.get(key, time.time()),
                                         self._arrivals.get(key, time.time()), "gone"))
        try:
            paths = list(self.directory.iterdir())
        except FileNotFoundError:
            return events
        for path in sorted(paths):
            if not self._accept(path):
                continue
            key = str(path.resolve())
            try:
                mark = fingerprint(path)
            except (OSError, PermissionError):
                continue
            if self._seen.get(key) == mark:
                continue
            # A completed/rejected file replaced later starts a fresh stability interval.
            if key in self._seen and path not in self._cache:
                self._arrivals.pop(key, None)
            self._arrivals.setdefault(key, time.time())
            self._pending_marks[key] = mark
            result = check_complete(path, self._cache, self.cfg)
            if result not in ("ok", "timeout", "not_image", "gone"):
                continue
            try:
                captured = capture_time(path) if result == "ok" else path.stat().st_mtime
            except FileNotFoundError:
                result, captured = "gone", self._arrivals[key]
            except OSError:
                # A temporary sharing violation must not terminate monitoring.
                continue
            identifier, replaces = self._allocate(path, key, mark)
            event = ImageEvent(identifier, path, key, mark, replaces,
                               captured,
                               self._arrivals[key],
                               None if result == "ok" else ("incomplete" if result == "timeout" else result))
            events.append(event)
            self._seen[key] = mark
            self._records[key] = {"id": identifier, "fingerprint": mark, "complete": False}
            self._cache.pop(path, None)
            self._pending_marks.pop(key, None)
        return sorted(events, key=lambda event: (event.capture_time, event.path.name))


def copy_event(event, directory):
    """Copy to an ASCII name and reject a source changed after its stable check."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (event.id + ".JPG")
    temporary = target.with_suffix(".JPG.part")
    if fingerprint(event.path) != event.fingerprint:
        raise OSError("source changed before copy")
    try:
        shutil.copyfile(str(event.path), str(temporary))
        if fingerprint(event.path) != event.fingerprint:
            raise OSError("source changed during copy")
        os.replace(str(temporary), str(target))
    finally:
        if temporary.exists():
            temporary.unlink()
    return target
