import pytest

import watch
from core.watchlist import Watchlist


def _setup(monkeypatch, tmp_path, *, watched=False):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid-123456789")
    wl = Watchlist(tmp_path / "watch.json")
    if watched:
        wl.set("sid-123456789", {"dm_channel": "D1", "thread_ts": "1.2"})
    monkeypatch.setattr(watch, "Watchlist", lambda: Watchlist(tmp_path / "watch.json"))
    monkeypatch.setattr(watch, "load_config", lambda: {
        "slack_bot_token": "xoxb-test",
        "notify_user": "U123",
    })
    monkeypatch.setattr(watch, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")  # hermetic: no real transcripts
    return tmp_path / "watch.json"


def _write_transcript(tmp_path, sid, *titles):
    proj = tmp_path / "projects" / "-home-user-somerepo"
    proj.mkdir(parents=True, exist_ok=True)
    lines = [f'{{"type":"custom-title","customTitle":"{t}","sessionId":"{sid}"}}' for t in titles]
    (proj / f"{sid}.jsonl").write_text("\n".join(lines) + "\n")


def test_enroll_creates_entry_and_posts_root(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(watch, "slack_api", lambda m, p, t: (
        calls.append(("api", m, p)) or {"ok": True, "channel": {"id": "D1"}}))
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        calls.append(("post", c, text, thread_ts)) or {"ok": True, "ts": "9.9"}))
    path = _setup(monkeypatch, tmp_path)

    watch.enroll("my-label")

    entry = Watchlist(path).get("sid-123456789")
    assert entry["dm_channel"] == "D1"
    assert entry["thread_ts"] == "9.9"
    assert entry["label"] == "my-label"
    assert calls[0][1] == "conversations.open"
    _, channel, text, thread_ts = calls[1]
    assert channel == "D1"
    assert "👀 Watching" in text
    assert "my-label" in text
    assert thread_ts is None  # root message, not threaded
    assert (tmp_path / "status").is_dir()
    out = capsys.readouterr().out
    assert "sid-123456789" in out  # FULL session id
    assert str(tmp_path / "status" / "sid-123456789.json") in out  # sentinel path


def test_enroll_twice_is_noop(monkeypatch, tmp_path, capsys):
    _setup(monkeypatch, tmp_path, watched=True)
    monkeypatch.setattr(watch, "slack_api",
                        lambda *a: pytest.fail("must not call slack when already watching"))
    watch.enroll(None)
    assert "Already watching" in capsys.readouterr().out


def test_unwatch_removes_and_posts(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        calls.append((c, text, thread_ts)) or {"ok": True}))
    path = _setup(monkeypatch, tmp_path, watched=True)

    watch.unwatch()

    assert Watchlist(path).get("sid-123456789") is None
    assert calls == [("D1", "🛑 Stopped watching", "1.2")]


def test_unwatch_removes_even_when_slack_fails(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        {"ok": False, "error": "channel_not_found"}))
    path = _setup(monkeypatch, tmp_path, watched=True)

    watch.unwatch()

    assert Watchlist(path).get("sid-123456789") is None  # removal proceeds
    out = capsys.readouterr().out
    assert "WARNING" in out
    assert "channel_not_found" in out


def test_enroll_without_session_id_exits(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    with pytest.raises(SystemExit):
        watch.enroll(None)


def test_session_title_last_rename_wins(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    _write_transcript(tmp_path, "sid-123456789", "old-name", "my-renamed-session")
    assert watch._session_title("sid-123456789") == "my-renamed-session"


def test_session_title_none_without_transcript(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    assert watch._session_title("sid-123456789") is None


def test_enroll_uses_rename_name_when_no_label(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(watch, "slack_api", lambda m, p, t: {"ok": True, "channel": {"id": "D1"}})
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        calls.append(text) or {"ok": True, "ts": "9.9"}))
    path = _setup(monkeypatch, tmp_path)
    _write_transcript(tmp_path, "sid-123456789", "my-renamed-session")

    watch.enroll(None)

    assert "👀 Watching *my-renamed-session* — " in calls[0]
    assert Watchlist(path).get("sid-123456789")["session_name"] == "my-renamed-session"


def test_enroll_label_overrides_rename_name(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(watch, "slack_api", lambda m, p, t: {"ok": True, "channel": {"id": "D1"}})
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        calls.append(text) or {"ok": True, "ts": "9.9"}))
    _setup(monkeypatch, tmp_path)
    _write_transcript(tmp_path, "sid-123456789", "my-renamed-session")

    watch.enroll("explicit-label")

    assert "👀 Watching *explicit-label* — " in calls[0]
    assert "my-renamed-session" not in calls[0]


def _mock_slack(monkeypatch, posts, *, post_resp=None):
    monkeypatch.setattr(watch, "slack_api", lambda m, p, t: {"ok": True, "channel": {"id": "D1"}})
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: (
        posts.append((c, text, thread_ts)) or (post_resp or {"ok": True, "ts": "9.9"})))


def test_say_posts_to_existing_thread(monkeypatch, tmp_path, capsys):
    posts = []
    _mock_slack(monkeypatch, posts)
    _setup(monkeypatch, tmp_path, watched=True)

    watch.say('line one\nline "two"')

    assert posts == [("D1", 'line one\nline "two"', "1.2")]
    assert "posted" in capsys.readouterr().out


def test_say_enrolls_when_unwatched(monkeypatch, tmp_path, capsys):
    posts = []
    _mock_slack(monkeypatch, posts)
    path = _setup(monkeypatch, tmp_path)

    watch.say("hello")

    entry = Watchlist(path).get("sid-123456789")
    assert entry["dm_channel"] == "D1"
    assert entry["thread_ts"] == "9.9"
    assert entry["label"] is None
    assert len(posts) == 2
    assert "👀 Watching" in posts[0][1] and posts[0][2] is None  # root
    assert posts[1] == ("D1", "hello", "9.9")
    assert "posted" in capsys.readouterr().out


def test_say_slack_failure_exit_1(monkeypatch, tmp_path, capsys):
    _mock_slack(monkeypatch, [], post_resp={"ok": False, "error": "channel_not_found"})
    _setup(monkeypatch, tmp_path, watched=True)

    with pytest.raises(SystemExit) as exc:
        watch.say("hi")

    assert exc.value.code not in (0, None)
    assert "channel_not_found" in str(exc.value.code)


def test_say_cli_dash_text_after_double_dash_posted_unchanged(monkeypatch, tmp_path):
    posts = []
    _mock_slack(monkeypatch, posts)
    _setup(monkeypatch, tmp_path, watched=True)
    monkeypatch.setattr("sys.argv", ["watch.py", "say", "--", "-x --flag"])

    watch.main()

    assert posts == [("D1", "-x --flag", "1.2")]


# -- Task 9: quiet mode ---------------------------------------------------------------

def _mock_enroll(monkeypatch, tmp_path):
    monkeypatch.setattr(watch, "slack_api", lambda m, p, t: {"ok": True, "channel": {"id": "D1"}})
    monkeypatch.setattr(watch, "post_message", lambda t, c, text, thread_ts=None: {"ok": True, "ts": "9.9"})
    return _setup(monkeypatch, tmp_path)


def test_enroll_quiet_stores_flag_and_prints_line(monkeypatch, tmp_path, capsys):
    path = _mock_enroll(monkeypatch, tmp_path)
    watch.enroll("lbl", quiet=True)
    assert Watchlist(path).get("sid-123456789")["quiet"] is True
    assert "Quiet: only sentinel pings and decisions will post.\n" in capsys.readouterr().out


def test_enroll_default_is_not_quiet_and_output_unchanged(monkeypatch, tmp_path, capsys):
    path = _mock_enroll(monkeypatch, tmp_path)
    watch.enroll("lbl")
    assert not Watchlist(path).get("sid-123456789").get("quiet")
    assert "Quiet" not in capsys.readouterr().out


@pytest.mark.parametrize("raw,label,quiet", [
    ("--quiet my label", "my label", True),
    ("--quiet", None, True),
    ("my label", "my label", False),
    ("", None, False),
    ("  --quiet   x ", "x", True),
    ("--quietly go", "--quietly go", False),
])
def test_enroll_args_parses_slash_command_input(monkeypatch, tmp_path, raw, label, quiet):
    seen = []
    monkeypatch.setattr(watch, "enroll", lambda l, quiet=False: seen.append((l, quiet)))
    monkeypatch.setattr("sys.argv", ["watch.py", "enroll", f"--args={raw}"])
    watch.main()
    assert seen == [(label, quiet)]


def test_enroll_label_flag_still_works(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(watch, "enroll", lambda l, quiet=False: seen.append((l, quiet)))
    monkeypatch.setattr("sys.argv", ["watch.py", "enroll", "--label", "x", "--quiet"])
    watch.main()
    assert seen == [("x", True)]


def test_quiet_on_off_flips_flag_keeps_thread(monkeypatch, tmp_path, capsys):
    path = _setup(monkeypatch, tmp_path, watched=True)
    watch.quiet("on")
    e = Watchlist(path).get("sid-123456789")
    assert e["quiet"] is True and e["thread_ts"] == "1.2"
    watch.quiet("off")
    e = Watchlist(path).get("sid-123456789")
    assert e["quiet"] is False and e["thread_ts"] == "1.2"


def test_quiet_on_unwatched_exits_1(monkeypatch, tmp_path, capsys):
    _setup(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as exc:
        watch.quiet("on")
    assert exc.value.code == 1
    assert "not being watched" in capsys.readouterr().err


def test_quiet_cli_dispatch(monkeypatch, tmp_path):
    path = _setup(monkeypatch, tmp_path, watched=True)
    monkeypatch.setattr("sys.argv", ["watch.py", "quiet", "on"])
    watch.main()
    assert Watchlist(path).get("sid-123456789")["quiet"] is True


def _install(dest, *extra):
    return watch.install_commands(dest, force="--force" in extra)


def test_install_commands_renders_placeholders(tmp_path):
    import sys

    import config
    assert _install(tmp_path / "cmds") == 0
    for name in ("watch.md", "unwatch.md"):
        text = (tmp_path / "cmds" / name).read_text()
        assert "{{" not in text
        assert f"Bash({sys.executable} {config.ORBY_DIR / 'watch.py'}:*)" in text
    assert "Bash(" in (tmp_path / "cmds" / "watch.md").read_text().splitlines()[1]


def test_install_commands_replaces_symlink_with_regular_file(tmp_path):
    cmds = tmp_path / "cmds"
    cmds.mkdir()
    target = tmp_path / "old.md"
    target.write_text("old")
    (cmds / "watch.md").symlink_to(target)
    assert _install(cmds) == 0
    assert not (cmds / "watch.md").is_symlink() and "{{" not in (cmds / "watch.md").read_text()
    assert target.read_text() == "old"


def test_install_commands_refuses_differing_file_without_force(tmp_path, capsys):
    cmds = tmp_path / "cmds"
    cmds.mkdir()
    (cmds / "watch.md").write_text("mine")
    assert _install(cmds) == 1
    assert (cmds / "watch.md").read_text() == "mine" and "--force" in capsys.readouterr().out
    assert _install(cmds, "--force") == 0
    assert (cmds / "watch.md").read_text() != "mine"


def test_install_commands_is_idempotent(tmp_path):
    cmds = tmp_path / "cmds"
    assert _install(cmds) == 0
    first = (cmds / "watch.md").read_text()
    assert _install(cmds) == 0
    assert (cmds / "watch.md").read_text() == first


def test_install_commands_cli_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["watch.py", "install-commands", "--dest", str(tmp_path)])
    with pytest.raises(SystemExit) as e:
        watch.main()
    assert e.value.code == 0 and (tmp_path / "unwatch.md").exists()


def test_install_commands_quotes_paths_with_spaces(monkeypatch, tmp_path):
    import config
    monkeypatch.setattr(config, "ORBY_DIR", tmp_path / "my orby")
    assert _install(tmp_path / "cmds") == 0
    text = (tmp_path / "cmds" / "watch.md").read_text()
    assert "'" + str(tmp_path / "my orby" / "watch.py") + "'" in text


def test_install_commands_processes_all_targets_before_failing(tmp_path, capsys):
    cmds = tmp_path / "cmds"
    cmds.mkdir()
    (cmds / "watch.md").write_text("mine")
    assert _install(cmds) == 1
    assert (cmds / "unwatch.md").exists()  # second target still written
    assert str(cmds / "watch.md") in capsys.readouterr().out
    assert [p.name for p in cmds.iterdir() if p.name.startswith(".")] == []
