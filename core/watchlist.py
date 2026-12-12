"""Watchlist store for push-mode session notifications.

Maps Claude Code session IDs to Slack DM threads. Written by watch.py
(enroll/unwatch), read by hooks/notify.py on every hook event.
Atomic writes and age-based pruning. Every write takes an exclusive flock on
the sidecar watch.json.lock, re-reads the file and applies only its own change,
so concurrent hook/bot/watch.py processes never lose each other's updates.
Reads stay lock-free.
"""

import contextlib
import fcntl
import json
import logging
import os
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import ORBY_DIR

log = logging.getLogger("orby.watchlist")

WATCH_FILE = ORBY_DIR / "watch.json"
MAX_WATCH_AGE_DAYS = 7


def _utcnow() -> datetime:
    """Naive UTC now: keeps the stored ISO format (no offset) that utcnow() wrote."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Watchlist:
    """Session-ID-to-DM-thread mapping with file persistence."""

    def __init__(self, path: Path | None = None,
                 is_live: Callable[[str], bool] | None = None):
        self.path = path or WATCH_FILE
        loaded = self._load()
        self.entries = self._prune(loaded, is_live)
        dropped = set(loaded) - set(self.entries)
        # Only an instance that can check liveness persists a prune; hook-style
        # instances (no is_live) filter in memory and never write it.
        if is_live is not None and dropped:
            with self._locked() as fresh:
                cutoff = self._cutoff()
                for sid in dropped:  # skip entries touched since we loaded
                    if sid in fresh and fresh[sid].get("last_ping", "") <= cutoff:
                        del fresh[sid]

    def get(self, session_id: str) -> dict | None:
        return self.entries.get(session_id)

    def set(self, session_id: str, data: dict):
        now = _utcnow().isoformat()
        data.setdefault("enrolled_at", now)
        data["last_ping"] = now
        with self._locked() as fresh:
            fresh[session_id] = data
        self.entries[session_id] = data

    def find_by_thread(self, channel: str, thread_ts: str) -> tuple[str, dict] | None:
        for sid, entry in self.entries.items():
            if entry.get("dm_channel") == channel and entry.get("thread_ts") == thread_ts:
                return sid, entry
        return None

    def touch(self, session_id: str):
        """Refresh last_ping so active watches survive the age prune. Never re-adds
        an entry another process removed since this instance loaded."""
        now = _utcnow().isoformat()
        with self._locked() as fresh:
            if session_id not in fresh:
                self.entries.pop(session_id, None)
                return
            fresh[session_id]["last_ping"] = now
        if session_id in self.entries:
            self.entries[session_id]["last_ping"] = now

    def update(self, session_id: str, **fields) -> bool:
        """Change only the named fields of one entry, under the lock. No-op (False) if it is gone."""
        with self._locked() as fresh:
            if session_id not in fresh:
                self.entries.pop(session_id, None)
                return False
            fresh[session_id].update(fields)
        if session_id in self.entries:
            self.entries[session_id].update(fields)
        return True

    def remove(self, session_id: str) -> bool:
        with self._locked() as fresh:
            removed = fresh.pop(session_id, None) is not None
        self.entries.pop(session_id, None)
        return removed

    @contextlib.contextmanager
    def _locked(self):
        """Yield the freshly re-read file under an exclusive lock, then save it."""
        lock_path = self.path.with_name(self.path.name + ".lock")
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                fresh = self._load()
                yield fresh
                self._save(fresh)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self) -> dict:
        if self.path.exists():
            try:
                return json.loads(self.path.read_text())
            except (json.JSONDecodeError, OSError):
                log.warning("Corrupt %s, starting fresh", self.path.name)
                return {}
        return {}

    def _save(self, entries: dict):
        # PID-unique temp name: concurrent hook processes must never share a temp file,
        # or interleaved writes could garble watch.json and silently wipe all enrollments.
        tmp = self.path.with_name(f"{self.path.stem}-{os.getpid()}-{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(entries, indent=2))
        tmp.rename(self.path)

    @staticmethod
    def _cutoff() -> str:
        return (_utcnow() - timedelta(days=MAX_WATCH_AGE_DAYS)).isoformat()

    @classmethod
    def _prune(cls, entries: dict, is_live: Callable[[str], bool] | None = None) -> dict:
        cutoff = cls._cutoff()
        return {k: v for k, v in entries.items()
                if v.get("last_ping", "") > cutoff or (is_live is not None and is_live(k))}
