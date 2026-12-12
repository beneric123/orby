import re
import shlex
import threading
import time

import pytest

from core import router as router_mod
from core.herdr import HerdrError, HerdrLaunchUncertain, HerdrTimeout, Terminal
from core.router import Reply, Router
from core.watchlist import Watchlist

CH, TS, SID = "D1", "100.1", "sess-1"


class FakeHerdr:
    def __init__(self, terminal=None, send_error=None):
        self.terminal = terminal or Terminal("t1", "orby-x", 42, "idle", None)
        self.send_error = send_error
        self.calls = []

    def resolve(self, session_id):
        return self.terminal

    def read_tail(self, address, lines=30):
        return "SCREEN TAIL"

    def send(self, address, text):
        self.calls.append(("send", address, text))
        if self.send_error:
            raise self.send_error

    def keys(self, address, *keys):
        self.calls.append(("keys", address, *keys))

    def interrupt(self, address):
        self.calls.append(("interrupt", address))

    def kill(self, address):
        self.calls.append(("kill", address))

    def rm(self, address):
        self.calls.append(("rm", address))
        if self.rm_error:
            raise self.rm_error

    rm_error = None
    listing = ()

    def list(self):
        return list(self.listing)


def make(tmp_path, herdr, **entry_extra):
    path = tmp_path / "watch.json"
    wl = Watchlist(path=path)
    wl.set(SID, {"dm_channel": CH, "thread_ts": TS, "session_name": "my-sess",
                 "cwd": "/work", **entry_extra})
    return Router(herdr, lambda: Watchlist(path=path), {}), path


def blocked(kind, msg="approve Bash: touch /tmp/x"):
    return Terminal("t1", "orby-x", 42, "blocked", kind, msg=msg)


def test_reply_delivered_and_acked(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "hello", []) == Reply(react="white_check_mark")
    assert h.calls == [("send", "t1", "hello")]


def test_reply_unknown_thread(tmp_path):
    r, _ = make(tmp_path, FakeHerdr())
    rep = r.handle_thread_reply(CH, "999.9", "hi", [])
    assert rep.text == "This thread isn't tied to a session."


def test_reply_session_not_running(tmp_path):
    h = FakeHerdr()
    h.terminal = None
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "hi", [])
    assert rep.text == "That session isn't running. Resume it with: cd /work && claude --resume sess-1"
    assert h.calls == []


def test_reply_with_shell_metachars(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    text = "$(rm -rf ~); `id` && echo 'x' | cat > /tmp/y \"q\" \\n"
    r.handle_thread_reply(CH, TS, text, [])
    assert h.calls == [("send", "t1", text)]


def test_file_only_reply(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "", ["/u/a.png"])
    assert h.calls == [("send", "t1", "[Uploaded file: /u/a.png]")]


def test_files_then_text(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "look", ["/u/a.png", "/u/b.png"])
    assert h.calls == [("send", "t1", "[Uploaded file: /u/a.png]\n[Uploaded file: /u/b.png]\nlook")]


def test_blocked_permission_free_text_not_typed(tmp_path):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "sure go ahead", [])
    assert h.calls == []
    assert "approve Bash: touch /tmp/x" in rep.text
    assert "SCREEN TAIL" in rep.text
    for word in ("approve", "reject", "1-9"):
        assert word in rep.text


@pytest.mark.parametrize("word", ["approve", "Approve", " approve "])
def test_blocked_permission_approve_sends_keys(tmp_path, word):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, word, [])
    assert rep == Reply(react="white_check_mark", text="Pressed 1 on: approve Bash: touch /tmp/x")
    assert h.calls == [("keys", "t1", "1")]


@pytest.mark.parametrize("word", ["reject", "REJECT"])
def test_blocked_permission_reject_sends_esc(tmp_path, word):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, word, [])
    assert h.calls == [("keys", "t1", "esc")]


def test_blocked_permission_digit(tmp_path):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "2", [])
    assert h.calls == [("keys", "t1", "2")]


def test_blocked_question_digit_only(tmp_path):
    h = FakeHerdr(blocked("question", "which one?"))
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "3", []) == Reply(
        react="white_check_mark", text="Pressed 3 on: which one?")
    assert h.calls == [("keys", "t1", "3")]
    for word in ("yes", "approve", "hello"):
        rep = r.handle_thread_reply(CH, TS, word, [])
        assert rep.text and "which one?" in rep.text
    assert h.calls == [("keys", "t1", "3")]


def test_blocked_auth_refuses_everything(tmp_path):
    h = FakeHerdr(blocked("auth", "login needed"))
    r, _ = make(tmp_path, h)
    for word in ("1", "yes", "hello"):
        rep = r.handle_thread_reply(CH, TS, word, [])
        assert "login needed" in rep.text
    assert h.calls == []


def test_blocked_with_files_not_typed(tmp_path):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "", ["/u/a.png"])
    assert h.calls == []


def test_send_failure_reported(tmp_path):
    h = FakeHerdr(send_error=HerdrError("terminal busy"))
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "hi", []) == Reply(text="Not delivered: terminal busy")


def test_keys_failure_reported(tmp_path):
    h = FakeHerdr(blocked("permission"))
    h.keys = lambda *a: (_ for _ in ()).throw(HerdrError("gone"))
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "approve", []).text == "Not delivered: gone"


def test_screen_command(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "!Screen", [])
    assert rep.text == "```\nSCREEN TAIL\n```"
    assert h.calls == []


def test_stop_command(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "!stop", [])
    assert h.calls == [("interrupt", "t1")]
    assert rep.react == "white_check_mark"


def test_status_command(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "!status", [])
    assert "my-sess" in rep.text and "idle" in rep.text and "/work" in rep.text
    assert h.calls == []


def test_commands_work_while_blocked(tmp_path):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "!stop", [])
    assert h.calls == [("interrupt", "t1")]


def test_kill_refused_for_non_dm_session(tmp_path):
    h = FakeHerdr()
    r, path = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "!kill", [])
    assert h.calls == []
    assert "hand-started" in rep.text
    assert Watchlist(path=path).get(SID) is not None


def test_kill_dm_session(tmp_path):
    h = FakeHerdr()
    h.terminal = Terminal("t1", "orby-x", 42, "idle", None)
    r, path = make(tmp_path, h, origin="dm", session_name="orby-x")
    rep = r.handle_thread_reply(CH, TS, "!kill", [])
    assert h.calls == [("kill", "t1"), ("rm", "t1")]
    assert Watchlist(path=path).get(SID) is None
    assert rep.text == "Session killed."


def test_kill_ignores_rm_failure(tmp_path, caplog):
    h = FakeHerdr()
    h.rm_error = HerdrError("hc rm exited 1: nope")
    r, path = make(tmp_path, h, origin="dm", session_name="orby-x")
    rep = r.handle_thread_reply(CH, TS, "!kill", [])
    assert h.calls == [("kill", "t1"), ("rm", "t1")]
    assert Watchlist(path=path).get(SID) is None
    assert rep.text == "Session killed."
    assert any("rm" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("name,sess", [
    ("my-hand", "my-hand"), (None, "orby-x"), ("orby-x", "other"), ("hand", "hand"), ("", "")])
def test_kill_refused_when_terminal_not_orby_launched(tmp_path, name, sess):
    h = FakeHerdr(Terminal("t1", name, 42, "idle", None))
    r, path = make(tmp_path, h, origin="dm", session_name=sess)
    rep = r.handle_thread_reply(CH, TS, "!kill", [])
    assert h.calls == []
    assert "hand-started" in rep.text
    assert Watchlist(path=path).get(SID) is not None


@pytest.mark.parametrize("text", ["!important fix this", "!stop.", "!kill 4242", "!ls"])
def test_unknown_bang_command_not_typed(tmp_path, text):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, text, [])
    assert h.calls == []
    assert rep.text.startswith("Unknown command.")


def test_concurrent_replies_serialized(tmp_path):
    h = FakeHerdr()
    active, overlap = [0], []

    def slow_send(address, text):
        active[0] += 1
        overlap.append(active[0])
        time.sleep(0.05)
        active[0] -= 1

    h.send = slow_send
    r, _ = make(tmp_path, h)
    ts = [threading.Thread(target=r.handle_thread_reply, args=(CH, TS, "x", [])) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert overlap == [1, 1, 1]


def test_unknown_state_not_typed(tmp_path):
    h = FakeHerdr(Terminal("t1", "orby-x", 42, "unknown", None))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "hi", [])
    assert h.calls == []
    assert rep.text == "Can't tell what that terminal is doing; not typed."


def test_screen_tail_capped_and_fenced(tmp_path):
    h = FakeHerdr()
    h.read_tail = lambda a, lines=30: "A" * 5000 + "```evil```"
    r, _ = make(tmp_path, h)
    t = r.handle_thread_reply(CH, TS, "!screen", []).text
    assert len(t) < 3100 and t.count("```") == 2 and "'''evil" in t


def test_error_text_capped(tmp_path):
    h = FakeHerdr(send_error=HerdrError("e" * 2000))
    r, _ = make(tmp_path, h)
    assert len(r.handle_thread_reply(CH, TS, "hi", []).text) <= len("Not delivered: ") + 500


def test_send_timeout_message(tmp_path):
    h = FakeHerdr(send_error=HerdrTimeout("hc send timed out"))
    r, _ = make(tmp_path, h)
    t = r.handle_thread_reply(CH, TS, "hi", []).text
    assert "May not have been delivered (timed out)" in t and "!screen" in t


def test_ambiguous_resolve_reported(tmp_path):
    h = FakeHerdr()
    h.resolve = lambda sid: (_ for _ in ()).throw(HerdrError("2 terminals are running this session"))
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "hi", []).text.startswith("Not delivered: 2 terminals")


def test_resume_hint_quotes_cwd(tmp_path):
    h = FakeHerdr()
    h.terminal = None
    r, _ = make(tmp_path, h, cwd="/my dir; rm")
    assert f"cd {shlex.quote('/my dir; rm')} &&" in r.handle_thread_reply(CH, TS, "x", []).text


@pytest.mark.parametrize("text", ["1 more thing", "12", "0", "yes please", "",
                                  "y", "y ", "yes", "Y", "n", "no", "NO"])
def test_blocked_permission_non_answers_type_nothing(tmp_path, text):
    h = FakeHerdr(blocked("permission"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, text, [])
    assert h.calls == []


def test_blocked_permission_trailing_space_approves(tmp_path):
    h = FakeHerdr(blocked("permission", msg="approve Bash: ls"))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "approve ", [])
    assert h.calls == [("keys", "t1", "1")]
    assert rep.text == "Pressed 1 on: approve Bash: ls"


@pytest.mark.parametrize("msg", ["trust this folder", None, "approveBash", "Approve x"])
def test_approve_refused_on_non_tool_permission_dialog(tmp_path, msg):
    h = FakeHerdr(blocked("permission", msg=msg))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "approve", [])
    assert h.calls == []
    assert "!screen" in rep.text and "digit" in rep.text and "SCREEN TAIL" in rep.text


def test_digit_and_reject_still_answer_non_tool_permission_dialog(tmp_path):
    h = FakeHerdr(blocked("permission", msg="trust this folder"))
    r, _ = make(tmp_path, h)
    r.handle_thread_reply(CH, TS, "1", [])
    r.handle_thread_reply(CH, TS, "reject", [])
    assert h.calls == [("keys", "t1", "1"), ("keys", "t1", "esc")]


def test_accepted_text_lists_no_yes_no_aliases():
    assert "y`" not in router_mod.ACCEPTED["permission"]
    assert "yes" not in router_mod.ACCEPTED["permission"]


@pytest.mark.parametrize("text", ["approve", "2", "hello"])
def test_dialog_msg_capped_at_300_in_replies(tmp_path, text):
    long_msg = "approve Bash: " + "x" * 1000
    h = FakeHerdr(blocked("permission", msg=long_msg))
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, text, [])
    assert long_msg[:300] in rep.text and long_msg[:301] not in rep.text


# -- Task 6: DM starts a session ------------------------------------------------

SPACE_LABELS = {"where": "my workspace / tab 1", "herdr.space": "sp-live",
                "herdr.tab": "tb", "other": "x"}


class DmHerdr:
    def __init__(self, terminals=(), launch_error=None, wl_path=None):
        self.terminals = list(terminals)
        self.launch_error = launch_error
        self.wl_path = wl_path
        self.calls = []
        self.entry_at_launch = None

    def list(self):
        return self.terminals

    def resolve(self, session_id):
        return next((t for t in self.terminals if t.labels.get("sid") == session_id), None)

    def run_claude(self, name, cwd, session_id, prompt, labels):
        self.calls.append(("run_claude", name, cwd, session_id, prompt, labels))
        if self.wl_path:
            self.entry_at_launch = Watchlist(path=self.wl_path).get(session_id)
        if self.launch_error:
            raise self.launch_error
        return Terminal("t-new", name, 77, "idle", None)

    trust_result = "not_needed"

    def sessions(self, terminals):
        out = {}
        for t in terminals:
            if t.labels.get("sid"):
                out.setdefault(t.labels["sid"], []).append(t)
        return out

    def accept_trust(self, address):
        self.calls.append(("accept_trust", address))
        return self.trust_result

    def keys(self, address, *keys):
        self.calls.append(("keys", address, *keys))


def dm(tmp_path, terminals=(), cfg=None, launch_error=None):
    path = tmp_path / "watch.json"
    h = DmHerdr(terminals, launch_error, wl_path=path)
    c = {"default_cwd": "/home/me", "max_working": 4, "max_open": 15, "herdr_space": None,
         "herdr_workspace": "", "owner_name": "Sam"}
    c.update(cfg or {})
    return Router(h, lambda: Watchlist(path=path), c), h, path


def orby_t(i, state="idle", name=None, labels=None):
    return Terminal(f"a{i}", name or f"orby-job-{i}", 100 + i, state, None, labels=labels or {})


def launched(h):
    return [c for c in h.calls if c[0] == "run_claude"]


def test_dm_starts_session_with_entry_first(tmp_path):
    r, h, path = dm(tmp_path, [orby_t(1, labels=SPACE_LABELS)],
                    cfg={"herdr_workspace": "my workspace"})
    rep = r.handle_top_level(CH, "200.5", "fix the build", [])
    (_, name, cwd, sid, prompt, labels), = launched(h)
    assert name == "orby-fix-the-build" and cwd == "/home/me"
    e = h.entry_at_launch
    assert e["dm_channel"] == CH and e["thread_ts"] == "200.5" and e["origin"] == "dm"
    assert e["session_name"] == name and e["cwd"] == "/home/me"
    assert e["label"] is None and e["repo"] is None and e["branch"] is None
    assert Watchlist(path=path).get(sid) is not None
    assert prompt.startswith("fix the build\n\n[Started from Sam's Slack DM to Orby. They are reading")
    assert prompt.endswith('turn ends, run: ' + router_mod.say_cmd() + ' -- "<text>". '
                           "Keep final messages short enough to read on a phone.]")
    assert labels == {"herdr.space": "sp-live", "orby.sid": sid}
    assert rep.react == "rocket" and f"`{name}`" in rep.text
    assert "!kill" in rep.text and "outside" not in rep.text
    assert ("accept_trust", "t-new") in h.calls


def test_dm_prompt_includes_file_lines_after_text(tmp_path):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", "look at this", ["/tmp/a.png"])
    prompt = launched(h)[0][4]
    assert prompt.startswith("[Uploaded file: /tmp/a.png]\nlook at this\n\n[Started from")


def test_dm_prompt_starting_with_dash_is_prefixed(tmp_path):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", "-rf this", [])
    assert launched(h)[0][4].startswith("Message from Sam: -rf this")


def test_dm_refused_at_4_working(tmp_path):
    terms = [orby_t(i, "working") for i in range(4)] + [orby_t(9)]
    r, h, path = dm(tmp_path, terms)
    rep = r.handle_top_level(CH, "1.1", "more", [])
    assert launched(h) == [] and rep.react is None
    assert "orby-job-0" in rep.text and "!kill" in rep.text
    assert Watchlist(path=path).entries == {}


def test_dm_allowed_with_4_idle(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(i, "idle") for i in range(4)])
    assert r.handle_top_level(CH, "1.1", "go", []).react == "rocket"


def test_dm_refused_at_15_open(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(i) for i in range(15)])
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h) == [] and "15" in rep.text and "!kill" in rep.text


def test_orby_test_terminals_not_counted(tmp_path):
    terms = [orby_t(i, "working", name=f"orby-test-{i}") for i in range(5)]
    terms += [Terminal("z", "other", 1, "working", None)]
    r, h, _ = dm(tmp_path, terms)
    assert r.handle_top_level(CH, "1.1", "go", []).react == "rocket"


@pytest.mark.parametrize("text", [
    "🚀🔥", "Fix: the *bug* in ~/a/b.py!!!",
    "a very long message with lots and lots of words " * 10, "ÄÖÜ ñ", "---", "x" * 200,
])
def test_slug_valid_for_hc(tmp_path, text):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", text, [])
    name = launched(h)[0][1]
    assert re.fullmatch(r"[a-z0-9_-]{1,32}", name) and name.startswith("orby-")
    assert not name.endswith("-") or name == "orby-session"


def test_slug_emoji_only_is_orby_session(tmp_path):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", "🚀🔥", [])
    assert launched(h)[0][1] == "orby-session"


def test_slug_first_four_words(tmp_path):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", "Fix the flaky login test today", [])
    assert launched(h)[0][1] == "orby-fix-the-flaky-login"


def test_slug_collision_suffix(tmp_path):
    taken = [orby_t(1, name="orby-fix-bug"), orby_t(2, name="orby-fix-bug-2")]
    r, h, _ = dm(tmp_path, taken)
    r.handle_top_level(CH, "1.1", "fix bug", [])
    assert launched(h)[0][1] == "orby-fix-bug-3"


def test_slug_collision_suffix_stays_within_32(tmp_path):
    long = "a" * 27  # orby- + 27 = 32
    r, h, _ = dm(tmp_path, [orby_t(1, name="orby-" + long)])
    r.handle_top_level(CH, "1.1", long, [])
    name = launched(h)[0][1]
    assert len(name) <= 32 and name.endswith("-2") and name != "orby-" + long


def test_launch_failure_removes_entry(tmp_path):
    r, h, path = dm(tmp_path, launch_error=HerdrError("hc run exited 1: boom"))
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert rep.text == "Couldn't start: hc run exited 1: boom" and rep.react is None
    assert Watchlist(path=path).entries == {}


def test_space_label_from_live_terminal(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, labels=SPACE_LABELS)],
                  cfg={"herdr_space": "sp-cfg", "herdr_workspace": "My Workspace"})
    r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5] == {"herdr.space": "sp-live", "orby.sid": launched(h)[0][3]}


def test_space_label_from_config_fallback(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, labels={"where": "elsewhere"})], cfg={"herdr_space": "sp-cfg"})
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5] == {"herdr.space": "sp-cfg", "orby.sid": launched(h)[0][3]}
    assert "outside" not in rep.text


def test_space_fallback_note(tmp_path):
    r, h, _ = dm(tmp_path, cfg={"herdr_workspace": "my workspace"})
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5] == {"orby.sid": launched(h)[0][3]}
    assert rep.react == "rocket" and "started outside the Orby workspace" in rep.text


def test_dm_unknown_bang_command(tmp_path):
    r, h, _ = dm(tmp_path)
    rep = r.handle_top_level(CH, "1.1", "!foo", [])
    assert rep.text == "Unknown command.\n" + router_mod.HELP_TEXT
    assert launched(h) == []


def test_sessions_command(tmp_path):
    r, h, path = dm(tmp_path, [Terminal("a1", "orby-one", 1, "working", None, labels={"sid": "s1"})])
    wl = Watchlist(path=path)
    wl.set("s1", {"dm_channel": CH, "thread_ts": "1", "session_name": "orby-one", "cwd": "/w1"})
    wl.set("s2", {"dm_channel": CH, "thread_ts": "2", "label": "my-label", "cwd": "/w2"})
    rep = r.handle_top_level(CH, "9.9", "!sessions", [])
    lines = rep.text.splitlines()
    assert len(lines) == 2 and launched(h) == []
    assert "orby-one" in lines[0] and "working" in lines[0] and "/w1" in lines[0]
    assert "my-label" in lines[1] and "not running" in lines[1] and "/w2" in lines[1]


def test_sessions_command_empty_and_list_error(tmp_path):
    r, h, path = dm(tmp_path)
    assert r.handle_top_level(CH, "9.9", "!sessions", []).text == "No watched sessions."
    Watchlist(path=path).set("s1", {"dm_channel": CH, "thread_ts": "1", "session_name": "n", "cwd": "/w"})

    def boom():
        raise HerdrError("hc down")
    h.list = boom
    assert r.handle_top_level(CH, "9.9", "!sessions", []).text == "Couldn't list sessions: hc down"


def test_sessions_command_caps_lines(tmp_path):
    r, h, path = dm(tmp_path)
    wl = Watchlist(path=path)
    for i in range(35):
        wl.set(f"s{i}", {"dm_channel": CH, "thread_ts": str(i), "session_name": f"n{i}", "cwd": "/w"})
    lines = r.handle_top_level(CH, "9.9", "!sessions", []).text.splitlines()
    assert len(lines) == 31 and lines[-1] == "…and 5 more"


def test_say_cmd_is_computed_from_python_and_orby_dir(tmp_path):
    import sys

    import config
    assert router_mod.say_cmd() == f"{sys.executable} {config.ORBY_DIR / 'watch.py'} say"
    r, _, _ = dm(tmp_path)
    assert f'run: {router_mod.say_cmd()} -- "<text>"' in r._dm_instructions()


def test_say_cmd_quotes_paths_with_spaces(monkeypatch, tmp_path):
    import config
    monkeypatch.setattr(config, "ORBY_DIR", tmp_path / "my orby")
    assert router_mod.say_cmd().split(" say")[0].endswith("'" + str(tmp_path / "my orby" / "watch.py") + "'")


def test_rendered_watch_template_say_command_matches_router(tmp_path):
    import sys

    import config
    import watch
    assert watch.install_commands(tmp_path, force=False) == 0
    rendered = (tmp_path / "watch.md").read_text()
    assert f'{router_mod.say_cmd()} -- "<text>"' in rendered
    assert sys.executable in rendered and str(config.ORBY_DIR) in rendered
    assert "{{" not in rendered


def test_owner_name_default_reaches_prompt_and_prefix(tmp_path):
    r, h, _ = dm(tmp_path, cfg={"owner_name": "the owner"})
    r.handle_top_level(CH, "1.1", "-x", [])
    prompt = launched(h)[0][4]
    assert prompt.startswith("Message from the owner: -x")
    assert "[Started from the owner's Slack DM to Orby. They are reading on Slack" in prompt


def test_owner_name_override_reaches_prompt_and_prefix(tmp_path):
    r, h, _ = dm(tmp_path, cfg={"owner_name": "Sam"})
    r.handle_top_level(CH, "1.1", "-x", [])
    prompt = launched(h)[0][4]
    assert prompt.startswith("Message from Sam: -x")
    assert "[Started from Sam's Slack DM to Orby." in prompt


def test_concurrent_starts_at_cap_minus_one_launch_once(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(i) for i in range(14)])
    real = h.run_claude

    def slow(*a, **kw):
        time.sleep(0.1)
        out = real(*a, **kw)
        h.terminals.append(Terminal("n", a[0], 1, "idle", None))
        return out
    h.run_claude = slow
    reps = []
    ths = [threading.Thread(target=lambda i=i: reps.append(
        r.handle_top_level(CH, f"{i}.1", f"job {i}", []))) for i in range(2)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert len(launched(h)) == 1 and sorted(bool(x.react) for x in reps) == [False, True]


def test_launch_failure_does_not_write_back_stale_watchlist(tmp_path):
    r, h, path = dm(tmp_path, launch_error=HerdrError("no"))
    real = h.run_claude

    def run(*a, **kw):
        Watchlist(path=path).set("other", {"dm_channel": CH, "thread_ts": "7", "cwd": "/x"})
        return real(*a, **kw)
    h.run_claude = run
    r.handle_top_level(CH, "1.1", "go", [])
    assert list(Watchlist(path=path).entries) == ["other"]


@pytest.mark.parametrize("text,expected", [
    ("test the login flow", "orby-dm-test-the-login-flow"),
    ("test", "orby-dm-test"),
])
def test_slug_never_enters_test_namespace(tmp_path, text, expected):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", text, [])
    assert launched(h)[0][1] == expected


def test_slug_test_namespace_collision_suffix(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, name="orby-dm-test")])
    r.handle_top_level(CH, "1.1", "test", [])
    name = launched(h)[0][1]
    assert name == "orby-dm-test-2" and not name.startswith("orby-test")


def test_launch_uncertain_keeps_entry(tmp_path):
    r, h, path = dm(tmp_path, launch_error=HerdrLaunchUncertain("timed out"))
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert rep.text == "May have started (couldn't confirm) - check !sessions before resending."
    assert rep.react is None and len(Watchlist(path=path).entries) == 1


def test_trust_unconfirmed_noted(tmp_path):
    r, h, _ = dm(tmp_path)
    h.trust_result = "unconfirmed"
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert rep.react == "rocket" and "couldn't confirm the folder-trust prompt" in rep.text
    h.trust_result = "accepted"
    assert "folder-trust" not in r.handle_top_level(CH, "2.1", "go2", []).text


def test_list_error_on_start(tmp_path):
    r, h, path = dm(tmp_path)

    def boom():
        raise HerdrError("hc down")
    h.list = boom
    assert r.handle_top_level(CH, "1.1", "go", []).text == "Couldn't start: hc down"
    assert Watchlist(path=path).entries == {}


def test_prompt_too_long_refused(tmp_path):
    r, h, path = dm(tmp_path)
    rep = r.handle_top_level(CH, "1.1", "é" * 60_000, [])
    assert rep.text == "Too long to start a session from - send it as a file attachment."
    assert launched(h) == [] and Watchlist(path=path).entries == {}


def test_stop_not_blocked_by_inflight_send(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    started, release = threading.Event(), threading.Event()
    orig = h.send

    def slow_send(addr, text):
        started.set()
        release.wait(5)
        orig(addr, text)
    h.send = slow_send
    t = threading.Thread(target=lambda: r.handle_thread_reply(CH, TS, "hello", []))
    t.start()
    assert started.wait(2)
    t0 = time.time()
    rep = r.handle_thread_reply(CH, TS, "!stop", [])
    assert time.time() - t0 < 1 and ("interrupt", "t1") in h.calls and rep.react == "white_check_mark"
    release.set()
    t.join()


# -- S1: DM sessions reachable by terminal name before their session id resolves --

TRUST_T = Terminal("t7", "orby-new", 70, "blocked", "permission",
                   labels={"orby.sid": SID}, msg="trust this folder")


def unresolved(listing):
    h = FakeHerdr()
    h.terminal = None
    h.listing = listing
    return h


@pytest.mark.parametrize("text,call", [
    ("1", ("keys", "t7", "1")), ("reject", ("keys", "t7", "esc")),
    ("!stop", ("interrupt", "t7"))])
def test_dm_fallback_answers_dialog_and_stop_by_name(tmp_path, text, call):
    h = unresolved([Terminal("t1", "orby-other", 1, "idle", None), TRUST_T])
    r, _ = make(tmp_path, h, origin="dm", session_name="orby-new")
    r.handle_thread_reply(CH, TS, text, [])
    assert h.calls == [call]


def test_dm_fallback_screen_and_status(tmp_path):
    h = unresolved([TRUST_T])
    r, _ = make(tmp_path, h, origin="dm", session_name="orby-new")
    assert r.handle_thread_reply(CH, TS, "!screen", []).text == "```\nSCREEN TAIL\n```"
    assert "orby-new: blocked" in r.handle_thread_reply(CH, TS, "!status", []).text


def test_dm_fallback_kill(tmp_path):
    h = unresolved([TRUST_T])
    r, path = make(tmp_path, h, origin="dm", session_name="orby-new")
    assert r.handle_thread_reply(CH, TS, "!kill", []).text == "Session killed."
    assert h.calls == [("kill", "t7"), ("rm", "t7")]
    assert Watchlist(path=path).get(SID) is None


def test_dm_fallback_free_text_not_typed(tmp_path):
    h = unresolved([Terminal("t7", "orby-new", 70, "working", None, labels={"orby.sid": SID})])
    r, _ = make(tmp_path, h, origin="dm", session_name="orby-new")
    rep = r.handle_thread_reply(CH, TS, "hello", [])
    assert h.calls == []
    assert "not typed" in rep.text and "!screen" in rep.text


@pytest.mark.parametrize("extra", [
    {"session_name": "orby-new"},                       # not origin dm
    {"origin": "dm", "session_name": "new"},            # name outside orby-
    {"origin": "dm", "session_name": "orby-missing"},   # no such live terminal
])
def test_no_fallback_outside_dm_orby_named_terminal(tmp_path, extra):
    h = unresolved([TRUST_T, Terminal("t8", "new", 1, "idle", None)])
    r, _ = make(tmp_path, h, **extra)
    for text in ("1", "!screen", "!kill"):
        assert r.handle_thread_reply(CH, TS, text, []).text.startswith("That session isn't running")
    assert h.calls == []


# -- S2: empty messages type and launch nothing ---------------------------------

@pytest.mark.parametrize("text", ["", "  \n "])
def test_empty_thread_reply_types_nothing(tmp_path, text):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, text, []) == Reply(text="Nothing to send (empty message).")
    assert h.calls == []


@pytest.mark.parametrize("text", ["", "  "])
def test_empty_top_level_dm_launches_nothing(tmp_path, text):
    r, h, path = dm(tmp_path)
    assert r.handle_top_level(CH, "1.1", text, []) == Reply(text="Nothing to send (empty message).")
    assert h.calls == [] and Watchlist(path=path).entries == {}


def test_file_only_top_level_dm_still_starts(tmp_path):
    r, h, _ = dm(tmp_path)
    assert r.handle_top_level(CH, "1.1", "", ["/u/a.png"]).react == "rocket"


# -- S6: !sessions shows orby-* terminals that lost their thread --------------------

def test_sessions_lists_orphan_orby_terminals_after_entries(tmp_path):
    terms = [Terminal("a1", "orby-one", 1, "working", None, labels={"sid": "s1"}),
             Terminal("a2", "orby-orphan", 2, "idle", None),
             Terminal("a3", "orby-two", 3, "blocked", "permission"),
             Terminal("a4", "orby-test-x", 4, "idle", None),
             Terminal("a5", "hand-made", 5, "idle", None),
             Terminal("a6", None, 6, "idle", None)]
    r, h, path = dm(tmp_path, terms)
    wl = Watchlist(path=path)
    wl.set("s1", {"dm_channel": CH, "thread_ts": "1", "session_name": "orby-one", "cwd": "/w1"})
    wl.set("s2", {"dm_channel": CH, "thread_ts": "2", "session_name": "orby-two", "cwd": "/w2"})
    lines = r.handle_top_level(CH, "9.9", "!sessions", []).text.splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("orby-one: working") and lines[1].startswith("orby-two: not running")
    assert lines[2] == "orby-orphan — idle (no thread)"


def test_sessions_orphans_only(tmp_path):
    r, h, _ = dm(tmp_path, [Terminal("a2", "orby-orphan", 2, "working", None)])
    assert r.handle_top_level(CH, "9.9", "!sessions", []).text == "orby-orphan — working (no thread)"


# -- C1: the fallback never reaches another session that reused the name ----------

@pytest.mark.parametrize("labels", [{}, {"orby.sid": "sess-B"}])
@pytest.mark.parametrize("text", ["!kill", "!stop", "1", "approve", "!screen"])
def test_dm_fallback_ignores_same_name_terminal_of_other_session(tmp_path, labels, text):
    other = Terminal("t9", "orby-new", 90, "blocked", "permission",
                     labels=labels, msg="approve Bash: rm -rf x")
    h = unresolved([other])
    r, path = make(tmp_path, h, origin="dm", session_name="orby-new")
    rep = r.handle_thread_reply(CH, TS, text, [])
    assert h.calls == []
    assert rep.text.startswith("That session isn't running")
    assert Watchlist(path=path).get(SID) is not None


def test_slug_skips_name_held_by_watch_entry_without_terminal(tmp_path):
    r, h, path = dm(tmp_path)
    Watchlist(path=path).set("old", {"dm_channel": CH, "thread_ts": "5", "origin": "dm",
                                     "session_name": "orby-fix-bug", "cwd": "/w"})
    r.handle_top_level(CH, "1.1", "fix bug", [])
    assert launched(h)[0][1] == "orby-fix-bug-2"


# -- thread links in !sessions and the top-level !to command ---------------------

URL = "https://example.slack.com/"


def test_thread_link_format():
    assert router_mod.thread_link(URL, "D123", "1700000000.000100") == \
        "<https://example.slack.com/archives/D123/p1700000000000100|thread>"


@pytest.mark.parametrize("args", [("", "D1", "1.1"), (None, "D1", "1.1"),
                                  (URL, "", "1.1"), (URL, None, "1.1"),
                                  (URL, "D1", ""), (URL, "D1", None)])
def test_thread_link_none_when_part_missing(args):
    assert router_mod.thread_link(*args) is None


def test_thread_link_url_without_trailing_slash():
    assert router_mod.thread_link("https://example.slack.com", "D1", "1.2") == \
        "<https://example.slack.com/archives/D1/p12|thread>"


def test_sessions_lines_carry_thread_link_not_orphans(tmp_path):
    r, h, path = dm(tmp_path, [Terminal("a2", "orby-orphan", 2, "idle", None)],
                    cfg={"workspace_url": URL})
    Watchlist(path=path).set("s1", {"dm_channel": CH, "thread_ts": "1.5",
                                    "session_name": "one", "cwd": "/w"})
    Watchlist(path=path).set("s2", {"session_name": "nolink", "cwd": "/w"})
    lines = r.handle_top_level(CH, "9.9", "!sessions", []).text.splitlines()
    assert lines[0].endswith(f" — <{URL}archives/D1/p15|thread>")
    assert "thread>" not in lines[1] and "archives" not in lines[1]
    assert lines[2] == "orby-orphan — idle (no thread)"


def test_sessions_no_link_without_workspace_url(tmp_path):
    r, h, path = dm(tmp_path)
    Watchlist(path=path).set("s1", {"dm_channel": CH, "thread_ts": "1.5",
                                    "session_name": "one", "cwd": "/w"})
    assert "archives" not in r.handle_top_level(CH, "9.9", "!sessions", []).text


class MultiHerdr(FakeHerdr):
    """resolve() answers per session id, so two entries reach two terminals."""
    def __init__(self, terms):
        super().__init__()
        self.terms = terms

    def resolve(self, session_id):
        return self.terms.get(session_id)


def to_setup(tmp_path, names=("api", "web"), states=None, cfg=None, **extra):
    path = tmp_path / "watch.json"
    wl = Watchlist(path=path)
    terms = {}
    for i, n in enumerate(names):
        sid = f"s-{n}"
        wl.set(sid, {"dm_channel": CH, "thread_ts": f"{i + 1}.5", "session_name": n,
                     "cwd": "/w", **extra})
        terms[sid] = (states or {}).get(n) or Terminal(f"t-{n}", n, i, "idle", None)
    h = MultiHerdr(terms)
    return Router(h, lambda: Watchlist(path=path), cfg if cfg is not None else {"workspace_url": URL}), h


def test_to_exact_match_delivers_to_right_session(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_top_level(CH, "9.9", "!to web hello there", [])
    assert h.calls == [("send", "t-web", "hello there")]
    assert rep == Reply(react="white_check_mark",
                        text=f"Sent to web - <{URL}archives/D1/p25|thread>")


def test_to_without_workspace_url_has_no_link(tmp_path):
    r, h = to_setup(tmp_path, cfg={})
    assert r.handle_top_level(CH, "9.9", "!to web hi", []) == \
        Reply(react="white_check_mark", text="Sent to web")


def test_to_unique_prefix_and_case_insensitive(tmp_path):
    r, h = to_setup(tmp_path)
    r.handle_top_level(CH, "9.9", "!TO We hi", [])
    assert h.calls == [("send", "t-web", "hi")]


def test_to_ambiguous_prefix_lists_names_sends_nothing(tmp_path):
    r, h = to_setup(tmp_path, names=("web-a", "web-b", "api"))
    rep = r.handle_top_level(CH, "9.9", "!to web hi", [])
    assert rep.text == "Several sessions match 'web': web-a, web-b"
    assert h.calls == []


def test_to_ambiguous_lists_at_most_10(tmp_path):
    r, h = to_setup(tmp_path, names=tuple(f"w{i:02d}" for i in range(12)))
    rep = r.handle_top_level(CH, "9.9", "!to w hi", [])
    assert len(rep.text.split(": ", 1)[1].split(", ")) == 10


def test_to_unknown_name_sends_nothing(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_top_level(CH, "9.9", "!to nope hi", [])
    assert rep.text == "No session named 'nope'. Try !sessions." and h.calls == []


@pytest.mark.parametrize("text", ["!to", "!to web", "!to   web   ", "!to  "])
def test_to_missing_name_or_message_is_usage(tmp_path, text):
    r, h = to_setup(tmp_path)
    assert r.handle_top_level(CH, "9.9", text, []).text == \
        "Usage: !to <session-name> <message>"
    assert h.calls == []


def test_to_exact_beats_longer_name_with_same_prefix(tmp_path):
    r, h = to_setup(tmp_path, names=("api-v2", "api"))
    r.handle_top_level(CH, "9.9", "!to api hi", [])
    assert h.calls == [("send", "t-api", "hi")]


def test_to_matches_label_when_no_session_name(tmp_path):
    path = tmp_path / "watch.json"
    Watchlist(path=path).set("s1", {"dm_channel": CH, "thread_ts": "1.5",
                                    "session_name": "", "label": "my-label", "cwd": "/w",
                                    "repo": "other-repo"})
    h = MultiHerdr({"s1": Terminal("t1", "x", 1, "idle", None)})
    r = Router(h, lambda: Watchlist(path=path), {})
    assert r.handle_top_level(CH, "9.9", "!to other hi", []).text.startswith("No session named")
    r.handle_top_level(CH, "9.9", "!to my-l hi", [])
    assert h.calls == [("send", "t1", "hi")]


def test_to_message_byte_identical(tmp_path):
    r, h = to_setup(tmp_path)
    msg = "echo $(rm -rf /) `x` ; a && b | c\n  line2 '\"q\" \\n"
    r.handle_top_level(CH, "9.9", f"!to api {msg}", [])
    assert h.calls == [("send", "t-api", msg)]


def test_to_passes_file_paths(tmp_path):
    r, h = to_setup(tmp_path)
    r.handle_top_level(CH, "9.9", "!to api look", ["/u/a.png"])
    assert h.calls == [("send", "t-api", "[Uploaded file: /u/a.png]\nlook")]


def test_to_blocked_target_types_nothing_and_names_session(tmp_path):
    blk = Terminal("t-api", "api", 1, "blocked", "permission", msg="approve Bash: ls")
    r, h = to_setup(tmp_path, states={"api": blk})
    rep = r.handle_top_level(CH, "9.9", "!to api just do it", [])
    assert h.calls == [] and rep.react is None
    assert rep.text.startswith("api: Blocked on permission") and "archives/D1/p15" in rep.text


def test_to_blocked_digit_presses_key(tmp_path):
    blk = Terminal("t-api", "api", 1, "blocked", "permission", msg="approve Bash: ls")
    r, h = to_setup(tmp_path, states={"api": blk})
    rep = r.handle_top_level(CH, "9.9", "!to api 1", [])
    assert h.calls == [("keys", "t-api", "1")] and rep.react == "white_check_mark"
    assert "Pressed 1 on" in rep.text and "archives/D1/p15" in rep.text


def test_to_screen_returns_screen(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_top_level(CH, "9.9", "!to api !screen", [])
    assert "SCREEN TAIL" in rep.text and "archives/D1/p15" in rep.text and h.calls == []


def test_to_kill_refused_on_hand_started_session(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_top_level(CH, "9.9", "!to api !kill", [])
    assert "hand-started" in rep.text and h.calls == []


def test_to_unknown_bang_command_refused(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_top_level(CH, "9.9", "!to api !wat", [])
    assert rep.text.startswith("api: Unknown command.") and h.calls == []


def test_to_session_not_running_prefixed(tmp_path):
    r, h = to_setup(tmp_path, states={})
    h.terms["s-api"] = None
    rep = r.handle_top_level(CH, "9.9", "!to api hi", [])
    assert rep.text.startswith("api: That session isn't running.") and h.calls == []


def test_to_inside_thread_is_unknown_command(tmp_path):
    r, h = to_setup(tmp_path)
    rep = r.handle_thread_reply(CH, "1.5", "!to web hi", [])
    assert rep.text.startswith("Unknown command.") and h.calls == []


def test_to_prefix_lookalike_is_unknown(tmp_path):
    r, h = to_setup(tmp_path)
    assert r.handle_top_level(CH, "9.9", "!tomorrow x y", []).text.startswith("Unknown command.")


def test_to_send_timeout_reported(tmp_path):
    r, h = to_setup(tmp_path)
    e = HerdrTimeout("slow")
    h.send_error = e
    rep = r.handle_top_level(CH, "9.9", "!to api hi", [])
    assert rep.text.startswith("api: May not have been delivered")


def test_plain_top_level_message_still_starts_session(tmp_path):
    r, h, _ = dm(tmp_path)
    assert r.handle_top_level(CH, "1.1", "go do it", []).react == "rocket"
    assert len(launched(h)) == 1


def test_workspace_set_and_found_uses_its_space_case_insensitively(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, labels=SPACE_LABELS)],
                 cfg={"herdr_workspace": "MY WORKSPACE", "herdr_space": "sp-cfg"})
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5]["herdr.space"] == "sp-live" and "outside" not in rep.text


def test_workspace_set_not_found_falls_back_to_space_id_without_note(tmp_path):
    r, h, _ = dm(tmp_path, cfg={"herdr_workspace": "my workspace", "herdr_space": "sp-cfg"})
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5]["herdr.space"] == "sp-cfg" and "outside" not in rep.text


def test_workspace_unset_space_id_used_without_note(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, labels=SPACE_LABELS)], cfg={"herdr_space": "sp-cfg"})
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert launched(h)[0][5]["herdr.space"] == "sp-cfg" and "outside" not in rep.text


def test_neither_configured_no_label_and_no_note(tmp_path):
    r, h, _ = dm(tmp_path, [orby_t(1, labels=SPACE_LABELS)])
    rep = r.handle_top_level(CH, "1.1", "go", [])
    assert "herdr.space" not in launched(h)[0][5] and "outside" not in rep.text


# -- !help ----------------------------------------------------------------------

def test_help_text_is_exact():
    t = router_mod.HELP_TEXT
    assert t.splitlines()[0] == "*Orby commands*" and "`!to <session-name> <message>`" in t
    assert t.splitlines()[-1] == ("A \u2705 means delivered. No \u2705 means it was not delivered: "
                                 "send it again.")
    assert t.count("`!help` \u2014 this list") == 2


def test_help_top_level_starts_nothing(tmp_path):
    r, h, _ = dm(tmp_path)
    rep = r.handle_top_level(CH, "1.1", " !HELP ", [])
    assert rep.text == router_mod.HELP_TEXT and h.calls == []


def test_plain_help_word_is_not_a_command(tmp_path):
    r, h, _ = dm(tmp_path)
    r.handle_top_level(CH, "1.1", "help", [])
    assert len(launched(h)) == 1


def test_help_in_tied_thread_types_nothing(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "!help", []).text == router_mod.HELP_TEXT
    assert h.calls == []


def test_help_in_untied_thread_answers_help(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, "999.9", "!Help ", []).text == router_mod.HELP_TEXT
    assert h.calls == []


def test_help_in_blocked_thread_sends_no_keys(tmp_path):
    h = FakeHerdr(blocked("permission", msg="Bash"))
    r, _ = make(tmp_path, h)
    assert r.handle_thread_reply(CH, TS, "!help", []).text == router_mod.HELP_TEXT
    assert h.calls == []


def test_unknown_thread_command_includes_help(tmp_path):
    h = FakeHerdr()
    r, _ = make(tmp_path, h)
    rep = r.handle_thread_reply(CH, TS, "!nope", [])
    assert rep.text == "Unknown command.\n" + router_mod.HELP_TEXT
