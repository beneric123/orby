import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.watchlist import Watchlist


def _wl(tmp_path):
    return Watchlist(tmp_path / "watch.json")


def test_set_get_roundtrip(tmp_path):
    wl = _wl(tmp_path)
    wl.set("sid-1", {"label": "x", "dm_channel": "D1", "thread_ts": "123.456"})
    entry = wl.get("sid-1")
    assert entry["label"] == "x"
    assert entry["enrolled_at"]
    assert entry["last_ping"]


def test_persists_across_instances(tmp_path):
    _wl(tmp_path).set("sid-1", {"label": "x"})
    assert Watchlist(tmp_path / "watch.json").get("sid-1")["label"] == "x"


def test_get_missing_returns_none(tmp_path):
    assert _wl(tmp_path).get("nope") is None


def test_remove(tmp_path):
    wl = _wl(tmp_path)
    wl.set("sid-1", {})
    assert wl.remove("sid-1") is True
    assert wl.get("sid-1") is None
    assert wl.remove("sid-1") is False


def test_touch_updates_last_ping(tmp_path):
    wl = _wl(tmp_path)
    wl.set("sid-1", {})
    wl.entries["sid-1"]["last_ping"] = "2000-01-01T00:00:00"
    wl.touch("sid-1")
    assert wl.get("sid-1")["last_ping"] > "2000-01-01T00:00:00"


def test_prunes_stale_entries(tmp_path):
    path = tmp_path / "watch.json"
    stale = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=8)).isoformat()
    fresh = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    path.write_text(json.dumps({"old": {"last_ping": stale}, "new": {"last_ping": fresh}}))
    wl = Watchlist(path)
    assert wl.get("old") is None
    assert wl.get("new") is not None


def test_atomic_write_no_tmp_left(tmp_path):
    wl = _wl(tmp_path)
    wl.set("sid-1", {})
    assert not list(tmp_path.glob("*.tmp"))
    assert json.loads((tmp_path / "watch.json").read_text())


def test_read_only_construction_does_not_write(tmp_path):
    Watchlist(tmp_path / "watch.json")
    assert not (tmp_path / "watch.json").exists()  # plain read never touches disk


def test_find_by_thread_hit_and_miss(tmp_path):
    wl = _wl(tmp_path)
    wl.set("sid-1", {"dm_channel": "D1", "thread_ts": "1.2"})
    wl.set("sid-2", {"dm_channel": "D1", "thread_ts": "3.4"})
    sid, entry = wl.find_by_thread("D1", "3.4")
    assert sid == "sid-2" and entry["thread_ts"] == "3.4"
    assert wl.find_by_thread("D1", "9.9") is None
    assert wl.find_by_thread("D2", "1.2") is None


def _stale_file(tmp_path):
    path = tmp_path / "watch.json"
    stale = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=8)).isoformat()
    path.write_text(json.dumps({"old": {"last_ping": stale}}))
    return path


def test_prune_keeps_live_entry_past_7_days(tmp_path):
    wl = Watchlist(_stale_file(tmp_path), is_live=lambda s: True)
    assert wl.get("old") is not None


def test_prune_drops_dead_entry_past_7_days(tmp_path):
    wl = Watchlist(_stale_file(tmp_path), is_live=lambda s: False)
    assert wl.get("old") is None


def test_temp_name_differs_across_threads(tmp_path, monkeypatch):
    import threading
    names = []
    real = Path.rename
    monkeypatch.setattr(Path, "rename", lambda self, t: (names.append(self.name), real(self, t))[1])
    wl = Watchlist(path=tmp_path / "w.json")
    wl.set("a", {})
    th = threading.Thread(target=lambda: wl.set("b", {}))
    th.start(); th.join()
    assert len(names) == 2 and names[0] != names[1]


# -- M2: cross-process updates re-read under a lock ----------------------------

def test_touch_keeps_entry_added_by_other_instance(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path).set("mine", {"dm_channel": "D1"})
    a = Watchlist(path)
    Watchlist(path).set("NEW", {"dm_channel": "D2"})
    a.touch("mine")
    on_disk = json.loads(path.read_text())
    assert set(on_disk) == {"mine", "NEW"}


def test_set_and_remove_keep_entries_added_by_other_instance(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path).set("old", {})
    a = Watchlist(path)
    Watchlist(path).set("NEW", {})
    a.set("mine", {})
    assert set(json.loads(path.read_text())) == {"old", "NEW", "mine"}
    a.remove("old")
    assert set(json.loads(path.read_text())) == {"NEW", "mine"}


def test_stale_touch_does_not_resurrect_removed_entry(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path).set("x", {})
    a = Watchlist(path)
    Watchlist(path).remove("x")
    a.touch("x")
    assert "x" not in json.loads(path.read_text())


def test_remove_reports_fresh_file_state(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path).set("x", {})
    a = Watchlist(path)
    Watchlist(path).remove("x")
    assert a.remove("x") is False


def test_mutation_waits_for_sidecar_lock(tmp_path):
    import fcntl
    import threading
    path = tmp_path / "watch.json"
    wl = Watchlist(path)
    with open(tmp_path / "watch.json.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        th = threading.Thread(target=lambda: wl.set("a", {}))
        th.start()
        th.join(0.3)
        assert th.is_alive() and not path.exists()  # blocked on the lock
        fcntl.flock(held, fcntl.LOCK_UN)
    th.join(2)
    assert not th.is_alive() and "a" in json.loads(path.read_text())


# -- M2b: only an is_live instance may persist a prune --------------------------

def test_hook_style_load_filters_stale_in_memory_only(tmp_path):
    path = _stale_file(tmp_path)
    wl = Watchlist(path)
    assert wl.get("old") is None
    assert "old" in json.loads(path.read_text())


def test_hook_style_mutation_does_not_persist_prune(tmp_path):
    path = _stale_file(tmp_path)
    Watchlist(path).set("new", {})
    assert set(json.loads(path.read_text())) == {"old", "new"}


def test_is_live_prune_persists_but_keeps_live_and_touched(tmp_path):
    path = tmp_path / "watch.json"
    stale = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=8)).isoformat()
    path.write_text(json.dumps({"dead": {"last_ping": stale}, "live": {"last_ping": stale}}))
    Watchlist(path, is_live=lambda s: s == "live")
    assert set(json.loads(path.read_text())) == {"live"}


def test_prune_save_rereads_and_skips_entry_touched_meanwhile(tmp_path):
    path = tmp_path / "watch.json"
    stale = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=8)).isoformat()
    path.write_text(json.dumps({"a": {"last_ping": stale}, "b": {"last_ping": stale}}))

    def is_live(sid):
        if sid == "b":  # another process touches "a" and adds "c" while we decide
            Watchlist(path).touch("a")
            Watchlist(path).set("c", {})
        return False
    Watchlist(path, is_live=is_live)
    assert set(json.loads(path.read_text())) == {"a", "c"}


def test_stored_timestamps_keep_naive_iso_format(tmp_path):
    import re
    wl = _wl(tmp_path)
    wl.set("sid-1", {})
    wl.touch("sid-1")
    e = json.loads((tmp_path / "watch.json").read_text())["sid-1"]
    for key in ("enrolled_at", "last_ping"):
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{6})?", e[key])


# -- Task 9: update ---------------------------------------------------------------------

def test_update_changes_only_named_fields(tmp_path):
    wl = _wl(tmp_path)
    wl.set("a", {"label": "x", "thread_ts": "1.2"})
    wl.set("b", {"label": "y"})
    wl.update("a", quiet=True)
    on_disk = json.loads((tmp_path / "watch.json").read_text())
    assert on_disk["a"]["quiet"] is True
    assert on_disk["a"]["label"] == "x" and on_disk["a"]["thread_ts"] == "1.2"
    assert "quiet" not in on_disk["b"]
    assert wl.get("a")["quiet"] is True


def test_update_survives_concurrent_set_by_other_instance(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path).set("a", {"label": "x"})
    stale = Watchlist(path)
    Watchlist(path).set("NEW", {"label": "n"})
    stale.update("a", quiet=True)
    on_disk = json.loads(path.read_text())
    assert set(on_disk) == {"a", "NEW"} and on_disk["a"]["quiet"] is True


def test_update_missing_id_is_noop(tmp_path):
    wl = _wl(tmp_path)
    wl.set("a", {})
    assert wl.update("nope", quiet=True) is False
    assert set(json.loads((tmp_path / "watch.json").read_text())) == {"a"}
    assert wl.get("nope") is None
