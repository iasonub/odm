"""Thread-safe, atomically persisted live-overlay state."""
import collections
import copy
import json
import os
from pathlib import Path
import threading
import time


class State:
    def __init__(self, session, directory, resume=False):
        self.session = session
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "manifest.json"
        self._lock = threading.RLock()
        self._items = {}
        self._sources = {}
        self._seq = 0
        self._runtime = {}
        if resume and self.path.exists():
            with self.path.open(encoding="utf-8") as stream:
                saved = json.load(stream)
            if saved.get("session") != session:
                raise ValueError("manifest session 与 --session 不一致")
            self._items = {item["id"]: item for item in saved.get("items", [])}
            self._sources = saved.get("sources", {})
            self._seq = max([saved.get("server_seq", 0)] +
                            [item.get("seq", 0) for item in self._items.values()])
        elif self.path.exists():
            raise FileExistsError("session 已存在，请使用 --resume 或新的 --session")

    def _save(self):
        body = {"session": self.session, "server_seq": self._seq,
                "items": sorted(self._items.values(), key=lambda item: item["seq"]),
                "sources": self._sources}
        temp = self.path.with_suffix(".json.tmp")
        with temp.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(body, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers (including antivirus/indexers) can briefly hold the
        # destination without FILE_SHARE_DELETE. Keep the previous manifest
        # intact and retry its atomic replacement for at most half a second.
        deadline = time.monotonic() + .5
        delay = .01
        while True:
            try:
                os.replace(str(temp), str(self.path))
                break
            except PermissionError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, .1)

    def publish(self, item):
        """Publish the latest revision; complete=False marks work needing resume."""
        with self._lock:
            record = copy.deepcopy(item)
            if not record.get("id"):
                raise ValueError("overlay id is required")
            # Reject malformed data before mutating the last valid in-memory snapshot.
            json.dumps(record, allow_nan=False)
            previous = self._items.get(record["id"])
            if previous and record.get("rev", 0) < previous.get("rev", 0):
                raise ValueError("overlay revision cannot go backwards")
            previous_items, previous_sources, previous_seq = self._items.copy(), self._sources.copy(), self._seq
            self._seq += 1
            record["seq"] = self._seq
            record.setdefault("updated_at", time.time())
            record.setdefault("rev", 0)
            record.setdefault("complete", True)
            self._items[record["id"]] = record
            if record.get("source_key") and record.get("fingerprint"):
                self._sources[record["source_key"]] = {
                    "id": record["id"], "fingerprint": record["fingerprint"],
                    "complete": record["complete"],
                    "capture_time": record.get("capture_time"),
                }
            try:
                self._save()
            except Exception:
                # API readers must only see durable publications. A failed
                # replacement must not advance their cursor or dedupe sources.
                self._items, self._sources, self._seq = previous_items, previous_sources, previous_seq
                raise
            return copy.deepcopy(record)

    def snapshot_since(self, since=0):
        with self._lock:
            return {"session": self.session, "server_seq": self._seq,
                    "items": copy.deepcopy(sorted(
                        [item for item in self._items.values() if item["seq"] > since],
                        key=lambda item: item["seq"]))}

    def source_records(self):
        with self._lock:
            return copy.deepcopy(self._sources)

    def set_runtime(self, **metrics):
        with self._lock:
            # Runtime fields are served by the same strict JSON API as records.
            # Validate before updating, so a bad metric cannot break /api/status.
            snapshot = copy.deepcopy(metrics)
            json.dumps(snapshot, allow_nan=False)
            self._runtime.update(snapshot)

    def status(self):
        with self._lock:
            result = {"session": self.session, "server_seq": self._seq,
                      "total": len(self._items),
                      "counts": dict(collections.Counter(
                          item.get("status", "unknown") for item in self._items.values()))}
            result.update(copy.deepcopy(self._runtime))
            return result
