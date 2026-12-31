"""Thread-safe, durably persisted live-overlay state.

Every publication is appended to a journal (one fsync'ed JSON line, cost independent of the session size).
manifest.json is rewritten from memory only every `compact_interval_s` seconds and on close(); rewriting
it on every publication cost about 0.14 s at 674 records and was the main reason the worker fell behind.
A resume loads manifest.json and then replays the journal lines that are newer.
"""
import collections
import copy
import json
import os
from pathlib import Path
import threading
import time


class State:
    def __init__(self, session, directory, resume=False, compact_interval_s=5.0):
        self.session = session
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "manifest.json"
        self.journal = self.directory / "manifest.journal.jsonl"
        self.compact_interval_s = compact_interval_s
        self._dirty, self._last_compact, self._journal_stream = False, time.monotonic(), None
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
        elif not resume and (self.path.exists() or self.journal.exists()):
            raise FileExistsError("session 已存在，请使用 --resume 或新的 --session")
        if resume and self.journal.exists():
            self._replay_journal()

    def _replay_journal(self):
        """Apply publications that are newer than manifest.json. A torn last line (crash) is ignored."""
        with self.journal.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                    record = entry["item"]
                    seq = record["seq"]
                except (ValueError, KeyError, TypeError):
                    break
                if seq <= self._seq:
                    continue
                self._seq = seq
                self._items[record["id"]] = record
                if entry.get("source"):
                    self._sources[entry["source"][0]] = entry["source"][1]
                self._dirty = True
        if self._dirty:
            self.compact()

    def _append(self, record, source):
        if self._journal_stream is None:
            self._journal_stream = self.journal.open("a", encoding="utf-8", newline="\n")
        stream = self._journal_stream
        stream.write(json.dumps({"item": record, "source": source}, ensure_ascii=False, allow_nan=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())

    def compact(self):
        """Rewrite manifest.json from memory and start a new journal."""
        with self._lock:
            self._save()
            if self._journal_stream is not None:
                self._journal_stream.close()
                self._journal_stream = None
            try:
                self.journal.unlink(missing_ok=True)
            except OSError:
                pass                                   # replay skips entries that the manifest already has
            self._dirty, self._last_compact = False, time.monotonic()

    def close(self):
        with self._lock:
            if self._dirty:
                self.compact()
            elif self._journal_stream is not None:
                self._journal_stream.close()
                self._journal_stream = None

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
            source = None
            if record.get("source_key") and record.get("fingerprint"):
                source = [record["source_key"], {
                    "id": record["id"], "fingerprint": record["fingerprint"],
                    "complete": record["complete"],
                    "capture_time": record.get("capture_time"),
                }]
                self._sources[source[0]] = source[1]
            try:
                self._append(record, source)
            except Exception:
                # API readers must only see durable publications. A failed
                # append must not advance their cursor or dedupe sources.
                self._items, self._sources, self._seq = previous_items, previous_sources, previous_seq
                raise
            self._dirty = True
            if time.monotonic() - self._last_compact >= self.compact_interval_s:
                try:
                    self.compact()
                except OSError:
                    pass                               # the journal still holds everything; retry later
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
