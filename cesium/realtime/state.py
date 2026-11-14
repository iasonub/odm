"""Thread-safe state with durable journal publications and periodic snapshots."""
import collections
import copy
import json
import math
import os
from pathlib import Path
import threading
import time


def _retry_permission(action):
    """Retry transient Windows file sharing conflicts for at most half a second."""
    deadline = time.monotonic() + .5
    delay = .01
    while True:
        try:
            return action()
        except PermissionError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, .1)


def _reject_constant(value):
    raise ValueError("non-finite JSON value: " + value)


def _finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        return _reject_constant(value)
    return parsed


def _open_journal(path):
    """Keep append costs low while allowing Windows snapshot cleanup."""
    if os.name != "nt":
        return path.open("a+b")
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # GENERIC_READ | GENERIC_WRITE; SHARE_READ | SHARE_WRITE | SHARE_DELETE;
    # OPEN_ALWAYS; FILE_ATTRIBUTE_NORMAL. Python's normal open omits DELETE.
    handle = create(str(path), 0xC0000000, 0x7, None, 4, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except Exception:
        kernel.CloseHandle(handle)
        raise
    try:
        return os.fdopen(fd, "r+b")
    except Exception:
        os.close(fd)
        raise


def _journal_entries(path):
    try:
        lines = path.read_bytes().splitlines(keepends=True)
    except FileNotFoundError:
        return []
    entries = []
    for index, line in enumerate(lines):
        try:
            if not line.endswith(b"\n"):
                break                          # an unconfirmed, torn final append
            entry = json.loads(line, parse_constant=_reject_constant, parse_float=_finite_float)
            record = entry["item"]
            if not isinstance(record["seq"], int) or not isinstance(record["id"], str):
                raise ValueError("invalid journal record")
            source = entry.get("source")
            if source is not None and (not isinstance(source, list) or len(source) != 2
                                       or not isinstance(source[0], str) or not isinstance(source[1], dict)):
                raise ValueError("invalid journal source")
        except (ValueError, KeyError, TypeError, UnicodeError) as exc:
            if index == len(lines) - 1:
                break
            raise ValueError("manifest journal contains a corrupt non-final record") from exc
        entries.append(entry)
    return entries


def load_manifest(directory):
    """Read a snapshot plus newer journal records without changing either file."""
    directory = Path(directory)
    journal, path = directory / "manifest.journal.jsonl", directory / "manifest.json"
    journal_exists = journal.exists()
    # Read the journal first so a concurrent compaction cannot remove updates
    # between reading an old snapshot and opening its journal.
    entries = _journal_entries(journal)
    try:
        with path.open(encoding="utf-8") as stream:
            saved = json.load(stream, parse_constant=_reject_constant, parse_float=_finite_float)
    except FileNotFoundError:
        if not journal_exists and not entries:
            raise
        saved = {"session": None, "server_seq": 0, "items": [], "sources": {}}
    items = {record["id"]: record for record in saved.get("items", [])}
    sources = dict(saved.get("sources", {}))
    seq = max([saved.get("server_seq", 0)] + [record.get("seq", 0) for record in items.values()])
    session = saved.get("session")
    for entry in entries:
        entry_session = entry.get("session")
        if session is None:
            session = entry_session
        elif entry_session is not None and entry_session != session:
            raise ValueError("manifest journal session 与 manifest 不一致")
        record = entry["item"]
        if record["seq"] <= seq:
            continue
        seq = record["seq"]
        items[record["id"]] = record
        if entry.get("source"):
            sources[entry["source"][0]] = entry["source"][1]
    return dict(saved, session=session, server_seq=seq,
                items=sorted(items.values(), key=lambda record: record["seq"]), sources=sources)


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
                saved = json.load(stream, parse_constant=_reject_constant, parse_float=_finite_float)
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
        saved = load_manifest(self.directory)
        if saved.get("session") not in (None, self.session):
            raise ValueError("manifest journal session 与 --session 不一致")
        self._items = {record["id"]: record for record in saved["items"]}
        self._sources, self._seq = saved["sources"], saved["server_seq"]
        # Compact even when only old records or a torn tail remain. Otherwise
        # the next append could become part of the unparseable final line.
        self._dirty = True
        self.compact()

    def _append(self, record, source):
        payload = (json.dumps({"session": self.session, "item": record, "source": source},
                              ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")

        def append():
            if self._journal_stream is None:
                self._journal_stream = _open_journal(self.journal)
            stream = self._journal_stream
            stream.seek(0, os.SEEK_END)
            start = stream.tell()
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            except Exception:
                # An unsuccessful fsync can leave a complete JSON line.
                # Remove it before allowing a retry or a future resume.
                try:
                    stream.seek(start)
                    stream.truncate()
                    stream.flush()
                    os.fsync(stream.fileno())
                finally:
                    self._close_journal()
                raise
        _retry_permission(append)

    def _close_journal(self):
        if self._journal_stream is not None:
            self._journal_stream.close()
            self._journal_stream = None

    def __del__(self):
        # Closing a discarded instance must not overwrite a newer resume's
        # snapshot. Normal shutdown calls close() explicitly to compact it.
        stream = getattr(self, "_journal_stream", None)
        if stream is not None:
            stream.close()

    def compact(self):
        """Atomically replace the snapshot before removing its journal."""
        with self._lock:
            self._save()
            self._close_journal()
            _retry_permission(lambda: self.journal.unlink(missing_ok=True))
            self._dirty, self._last_compact = False, time.monotonic()

    def close(self):
        with self._lock:
            try:
                if self._dirty:
                    self.compact()
            finally:
                self._close_journal()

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
        _retry_permission(lambda: os.replace(str(temp), str(self.path)))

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
                    pass                       # the journal is durable; retry later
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
