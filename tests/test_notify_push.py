import io
import json
import sys

import pytest

import core.classify
import core.slack
from core.watchlist import Watchlist
from hooks import notify


@pytest.fixture
def wl(tmp_path):
    wl = Watchlist(tmp_path / "watch.json")
    wl.set("sid-123", {"dm_channel": "D1", "thread_ts": "1.2"})
    return wl


def _capture_posts(monkeypatch):
    calls = []
    monkeypatch.setattr(core.slack, "post_message", lambda token, channel, text, thread_ts=None: (
        calls.append({"channel": channel, "text": text, "thread_ts": thread_ts}) or {"ok": True}))
    return calls


def test_stop_posts_classified_reply(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    monkeypatch.setattr(core.classify, "classify_stop", lambda sid, text: f"📋 *Done*\n{text}")
    wl.entries["sid-123"]["last_ping"] = "2000-01-01T00:00:00"
    notify._handle_push("Stop", {"last_assistant_message": "wrapped up"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert calls == [{"channel": "D1", "text": "📋 *Done*\nwrapped up", "thread_ts": "1.2"}]
    assert wl.get("sid-123")["last_ping"] > "2000-01-01T00:00:00"  # touch() refreshed it


def test_notification_posts_needs_input(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Notification", {"message": "Permission needed"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert calls[0]["text"] == "⏸️ *Needs input* — Permission needed"


def test_session_end_keeps_entry(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("SessionEnd", {}, "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert calls[0]["text"] == "🏁 Session ended"
    assert wl.get("sid-123") is not None  # thread replies can still resume the session


def test_stop_dm_origin_posts_full_message(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    monkeypatch.setattr(core.classify, "classify_stop",
                        lambda sid, text: pytest.fail("DM sessions get the full message"))
    wl.entries["sid-123"]["origin"] = "dm"
    long_text = "\n\n".join(f"paragraph {i} " + "x" * 90 for i in range(90))
    assert len(long_text) > 9000
    notify._handle_push("Stop", {"last_assistant_message": long_text},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert len(calls) > 1
    assert all(c["channel"] == "D1" and c["thread_ts"] == "1.2" for c in calls)
    assert all(len(c["text"]) <= 3800 for c in calls)
    assert "\n\n".join(c["text"] for c in calls) == long_text


def test_stop_watch_origin_unchanged(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    monkeypatch.setattr(core.classify, "classify_stop", lambda sid, text: "one-liner")
    notify._handle_push("Stop", {"last_assistant_message": "x" * 9000},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert [c["text"] for c in calls] == ["one-liner"]


def test_hook_log_rotates(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "ORBY_DIR", tmp_path)
    log = tmp_path / "hooks.log"
    for _ in range(5):
        log.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        notify._log("line")
    assert log.read_text() == "line\n"
    assert {p.name for p in tmp_path.glob("hooks.log*")} == {
        "hooks.log", "hooks.log.1", "hooks.log.2", "hooks.log.3"}


def test_pre_tool_use_is_silent(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("PreToolUse", {"tool_name": "Bash"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert calls == []


def test_extract_stop_text_string():
    assert notify._extract_stop_text({"last_assistant_message": "hi"}) == "hi"


def test_extract_stop_text_dict_blocks():
    msg = {"content": [{"type": "text", "text": "a"},
                       {"type": "tool_use"},
                       {"type": "text", "text": "b"}]}
    assert notify._extract_stop_text({"last_assistant_message": msg}) == "ab"


def test_main_watched_session_returns_even_when_push_errors(monkeypatch, tmp_path):
    """A push failure for a watched session is swallowed, not raised."""
    wl = Watchlist(tmp_path / "watch.json")
    wl.set("sid-x", {"dm_channel": "D1", "thread_ts": "1.2"})
    monkeypatch.setattr(notify, "Watchlist", lambda: Watchlist(tmp_path / "watch.json"))
    monkeypatch.setattr(notify, "load_config",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(sys, "argv", ["notify.py", "--event", "Stop"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "sid-x"})))
    notify.main()  # must swallow the error and return without raising


def test_main_routes_watched_session_to_push(monkeypatch, tmp_path):
    wl = Watchlist(tmp_path / "watch.json")
    wl.set("sid-x", {"dm_channel": "D1", "thread_ts": "1.2"})
    calls = []
    monkeypatch.setattr(notify, "Watchlist", lambda: Watchlist(tmp_path / "watch.json"))
    monkeypatch.setattr(notify, "load_config", lambda: {"slack_bot_token": "xoxb"})
    monkeypatch.setattr(notify, "_handle_push",
                        lambda event, hook_data, sid, entry, watchlist, token: calls.append((event, sid, token)))
    monkeypatch.setattr(sys, "argv", ["notify.py", "--event", "Stop"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "sid-x"})))
    notify.main()
    assert calls == [("Stop", "sid-x", "xoxb")]


def test_main_unwatched_session_posts_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "Watchlist", lambda: Watchlist(tmp_path / "watch.json"))
    monkeypatch.setattr(notify, "load_config",
                        lambda: pytest.fail("must not load config for an unwatched session"))
    monkeypatch.setattr(sys, "argv", ["notify.py", "--event", "Stop"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "other"})))
    notify.main()


# -- S4: DM sessions: bounded replies, no idle pings ------------------------------

TRUNC = "\n…(truncated; ask me for the rest)"


def _paragraphs(n):
    return "\n\n".join(f"paragraph {i} " + "x" * 90 for i in range(n))


def test_stop_dm_origin_caps_at_8_chunks(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    wl.entries["sid-123"]["origin"] = "dm"
    notify._handle_push("Stop", {"last_assistant_message": _paragraphs(400)},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert len(calls) == 8
    assert calls[-1]["text"].endswith(TRUNC)
    assert all(len(c["text"]) <= 3800 for c in calls)
    assert not any(c["text"].endswith(TRUNC) for c in calls[:-1])


def test_stop_dm_origin_8_chunks_not_truncated(monkeypatch, wl):
    from formatter import split_message
    calls = _capture_posts(monkeypatch)
    wl.entries["sid-123"]["origin"] = "dm"
    n = next(n for n in range(200, 400) if len(split_message(_paragraphs(n))) == 8)
    notify._handle_push("Stop", {"last_assistant_message": _paragraphs(n)},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert len(calls) == 8 and not calls[-1]["text"].endswith(TRUNC)


def test_dm_origin_idle_notification_skipped(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    wl.entries["sid-123"]["origin"] = "dm"
    notify._handle_push("Notification", {"message": "Claude is waiting for your input"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert calls == []
    notify._handle_push("Notification", {"message": "Claude needs your permission to use Bash"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert [c["text"] for c in calls] == [
        "⏸️ *Needs input* — Claude needs your permission to use Bash"]


def test_watch_origin_idle_notification_still_posts(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Notification", {"message": "Claude is waiting for your input"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert len(calls) == 1


# -- S5: the hot hook path stays light ---------------------------------------------

def test_unwatched_hook_event_skips_slack_classify_formatter_imports(tmp_path):
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    script = (
        "import io, json, sys\n"
        f"sys.path.insert(0, {str(root)!r})\n"
        "from pathlib import Path\n"
        "sys.argv = ['notify.py', '--event', 'PreToolUse']\n"
        "sys.stdin = io.StringIO(json.dumps({'session_id': 'unwatched'}))\n"
        "from hooks import notify\n"
        f"notify.ORBY_DIR = Path({str(tmp_path)!r})\n"
        "notify.main()\n"
        "print(json.dumps(sorted(m for m in ('core.slack', 'core.classify', 'formatter')"
        " if m in sys.modules)))\n"
    )
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         env=env, cwd=tmp_path, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


# -- push log lines never echo Slack's response (it can contain message text) -------

def _capture_logs_and_respond(monkeypatch, resp):
    logs = []
    monkeypatch.setattr(notify, "_log", logs.append)
    monkeypatch.setattr(core.slack, "post_message", lambda *a, **kw: resp)
    return logs


def test_push_log_has_only_ok_and_error_code(monkeypatch, wl):
    logs = _capture_logs_and_respond(
        monkeypatch, {"ok": True, "ts": "9.9", "message": {"text": "SECRET reply"}})
    notify._handle_push("Notification", {"message": "x"}, "sid-123", wl.get("sid-123"), wl, "xoxb")
    wl.entries["sid-123"]["origin"] = "dm"
    notify._handle_push("Stop", {"last_assistant_message": "SECRET reply"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert logs == ["  push[Notification]: ok=True error=-", "  push[Stop]: ok=True error=-"]


def test_push_log_failure_shows_slack_error_code(monkeypatch, wl):
    logs = _capture_logs_and_respond(monkeypatch, {"ok": False, "error": "channel_not_found"})
    notify._handle_push("SessionEnd", {}, "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert logs == ["  push[SessionEnd]: ok=False error=channel_not_found"]


@pytest.mark.parametrize("payload,posted", [
    ({"notification_type": "idle_prompt", "message": "Ready when you are"}, False),
    ({"notification_type": "permission_prompt", "message": "Claude is waiting for your input"},
     True),
    ({"message": "Claude is waiting for your input"}, False),  # no type: text fallback
    ({"message": "Claude needs your permission to use Bash"}, True),
])
def test_dm_idle_skip_prefers_notification_type(monkeypatch, wl, payload, posted):
    calls = _capture_posts(monkeypatch)
    wl.entries["sid-123"]["origin"] = "dm"
    notify._handle_push("Notification", payload, "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert bool(calls) is posted


def test_watch_origin_idle_prompt_type_still_posts(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Notification", {"notification_type": "idle_prompt", "message": "m"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert len(calls) == 1


# -- Task 9: per-watch quiet mode -----------------------------------------------------

@pytest.fixture
def qwl(wl):
    wl.entries["sid-123"]["quiet"] = True
    wl.entries["sid-123"]["last_ping"] = "2000-01-01T00:00:00"
    return wl


def _sentinel(sid="sid-123", **data):
    d = core.classify.STATUS_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.json").write_text(json.dumps(data))
    return d / f"{sid}.json"


def test_quiet_stop_without_sentinel_posts_nothing_but_touches(monkeypatch, qwl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Stop", {"last_assistant_message": "PR https://github.com/a/b/pull/1"},
                        "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert calls == []
    assert qwl.get("sid-123")["last_ping"] > "2000-01-01T00:00:00"


def test_quiet_stop_with_sentinel_posts_once_and_consumes(monkeypatch, qwl):
    calls = _capture_posts(monkeypatch)
    path = _sentinel(category="input", summary="pick A or B")
    notify._handle_push("Stop", {"last_assistant_message": "ignored"},
                        "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert [c["text"] for c in calls] == ["⏸️ *Needs input*\npick A or B"]
    assert not path.exists()
    assert qwl.get("sid-123")["last_ping"] > "2000-01-01T00:00:00"


def test_quiet_stop_dm_origin_is_sentinel_only(monkeypatch, qwl):
    calls = _capture_posts(monkeypatch)
    qwl.entries["sid-123"]["origin"] = "dm"
    notify._handle_push("Stop", {"last_assistant_message": "long reply"},
                        "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert calls == []


@pytest.mark.parametrize("payload", [
    {"notification_type": "idle_prompt", "message": "Ready"},
    {"message": "Claude is waiting for your input"},
])
def test_quiet_idle_notification_skipped(monkeypatch, qwl, payload):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Notification", payload, "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert calls == []


def test_quiet_permission_notification_posts(monkeypatch, qwl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Notification", {"message": "Claude needs your permission to use Bash"},
                        "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert [c["text"] for c in calls] == [
        "⏸️ *Needs input* — Claude needs your permission to use Bash"]


def test_quiet_session_end_posts(monkeypatch, qwl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("SessionEnd", {}, "sid-123", qwl.get("sid-123"), qwl, "xoxb")
    assert [c["text"] for c in calls] == ["🏁 Session ended"]


def test_non_quiet_stop_without_sentinel_still_falls_back(monkeypatch, wl):
    calls = _capture_posts(monkeypatch)
    notify._handle_push("Stop", {"last_assistant_message": "wrapped up"},
                        "sid-123", wl.get("sid-123"), wl, "xoxb")
    assert [c["text"] for c in calls] == ["📋 *Done*\nwrapped up"]
