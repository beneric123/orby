import json
import subprocess

import pytest

from core.herdr import Herdr, HerdrError

LS = {"terminals": [
    {"address": "t1", "state": "live", "status": "idle"},
    {"address": "t2", "state": "live", "status": "working"},
]}


def _get(addr, pid, status=None, name=None, labels=None):
    d = {"address": addr, "name": name, "labels": labels or {},
         "foreground": {"pid": pid, "argv": ["claude"]} if pid else None}
    if status:
        d["status"] = status
    return d


class FakeRun:
    def __init__(self, gets, rc=0, ls=LS, out=None):
        self.gets, self.rc, self.ls, self.calls, self.timeouts = gets, rc, ls, [], []
        self.out = out

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        self.timeouts.append(kw.get("timeout"))
        assert kw.get("shell") is not True
        if self.out is not None:
            out = self.out
        elif argv[:3] == ["hc", "ls", "--json"]:
            out = json.dumps(self.ls)
        elif argv[:2] == ["hc", "get"]:
            if argv[-1] not in self.gets:
                return subprocess.CompletedProcess(argv, 3, "", "gone")
            out = json.dumps(self.gets[argv[-1]])
        else:
            out = "{}"
        return subprocess.CompletedProcess(argv, self.rc, out, "boom" if self.rc else "")


def _herdr(tmp_path, gets, procstart=None, **kw):
    ps = procstart or (lambda pid: "111")
    return Herdr(run=FakeRun(gets, **kw), sessions_dir=tmp_path, proc_start=ps)


def _pidfile(tmp_path, pid, sid, start="111"):
    (tmp_path / f"{pid}.json").write_text(json.dumps({"sessionId": sid, "procStart": start}))


def test_resolve_matches_session_id(tmp_path):
    _pidfile(tmp_path, 100, "other")
    _pidfile(tmp_path, 200, "sid-x")
    h = _herdr(tmp_path, {"t1": _get("t1", 100), "t2": _get("t2", 200)})
    t = h.resolve("sid-x")
    assert t.address == "t2" and t.pid == 200


def test_resolve_after_resume_new_pid(tmp_path):
    _pidfile(tmp_path, 100, "sid-x")
    h = _herdr(tmp_path, {"t1": _get("t1", 100), "t2": _get("t2", 200)})
    assert h.resolve("sid-x").address == "t1"
    (tmp_path / "100.json").unlink()
    _pidfile(tmp_path, 300, "sid-x")
    h = _herdr(tmp_path, {"t1": _get("t1", None), "t2": _get("t2", 300)})
    assert h.resolve("sid-x").address == "t2"


def test_resolve_ignores_reused_pid(tmp_path):
    _pidfile(tmp_path, 100, "sid-x", start="111")
    h = _herdr(tmp_path, {"t1": _get("t1", 100), "t2": _get("t2", None)},
               procstart=lambda pid: "999")
    assert h.resolve("sid-x") is None


def test_resolve_none_when_not_running(tmp_path):
    h = _herdr(tmp_path, {"t1": _get("t1", 100), "t2": _get("t2", 200)})
    assert h.resolve("sid-x") is None


def test_send_passes_text_as_single_arg(tmp_path):
    h = _herdr(tmp_path, {})
    text = '-x `id` $(rm) "q"\nline2'
    h.send("t1", text)
    argv = h._run.calls[-1]
    assert argv.count(text) == 1 and argv[-1] == text
    assert argv[:5] == ["hc", "send", "--json", "--", "t1"]
    assert "--force" not in argv
    assert h._run.timeouts[-1] == 90


@pytest.mark.parametrize("text", ["-x", "--help", "- echo x"])
def test_send_dash_text_follows_double_dash(tmp_path, text):
    h = _herdr(tmp_path, {})
    h.send("t1", text)
    assert h._run.calls[-1] == ["hc", "send", "--json", "--", "t1", text]


def test_send_raises_on_nonzero(tmp_path):
    h = _herdr(tmp_path, {}, rc=1)
    with pytest.raises(HerdrError):
        h.send("t1", "hi")


def test_blocked_kind_parsed(tmp_path):
    st = {"app": "claude-code", "state": "blocked", "kind": "permission", "msg": "approve Bash: ls"}
    h = _herdr(tmp_path, {"t1": _get("t1", 100, st, name="n", labels={"a": "b"}),
                          "t2": _get("t2", None)})
    t = h.list()[0]
    assert (t.state, t.blocked_kind, t.msg) == ("blocked", "permission", "approve Bash: ls")
    assert t.name == "n" and t.labels == {"a": "b"}
    assert h.list()[1].state == "unknown"


def test_run_claude_argv(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/zsh")
    h = _herdr(tmp_path, {"nm": _get("t9", 5, name="nm")})
    t = h.run_claude("nm", "/work", "uuid-1", "do $(it) -x", {"herdr.space": "sp1"})
    argv = h._run.calls[0]
    assert argv[:4] == ["hc", "run", "--bg", "--keep"]
    assert "--no-parent" in argv and "herdr.space=sp1" in argv
    # through a login shell: herdr's own PATH may not have claude on it
    i = argv.index("--")
    assert argv[i + 1:i + 6] == ["/bin/zsh", "-lic", 'exec claude "$@"', "claude", "--session-id"]
    assert argv[argv.index("--session-id") + 1] == "uuid-1"
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    assert argv[-1] == "do $(it) -x"
    assert t.address == "t9"


def test_run_claude_without_shell_starts_claude_directly(tmp_path, monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    h = _herdr(tmp_path, {"nm": _get("t9", 5, name="nm")})
    h.run_claude("nm", "/work", "uuid-1", "p", {})
    argv = h._run.calls[0]
    assert argv[argv.index("--") + 1:][:2] == ["claude", "--session-id"]


def test_other_commands(tmp_path):
    h = _herdr(tmp_path, {"t1": _get("t1", None)})
    h.keys("t1", "down", "enter")
    h.interrupt("t1")
    h.kill("t1")
    h.read_tail("t1", 5)
    h._get("t1")
    h.rm("t1")
    c = h._run.calls
    assert c[0] == ["hc", "keys", "--", "t1", "down", "enter"]
    assert c[1] == ["hc", "interrupt", "--", "t1"]
    assert c[2] == ["hc", "kill", "--", "t1"]
    assert c[3] == ["hc", "read", "--lines", "5", "--", "t1"]
    assert c[4] == ["hc", "get", "--json", "--", "t1"]
    assert c[5] == ["hc", "rm", "--", "t1"]


def test_list_skips_terminal_whose_get_fails(tmp_path):
    h = _herdr(tmp_path, {"t2": _get("t2", 200)})  # t1 exited between ls and get
    assert [t.address for t in h.list()] == ["t2"]


def test_non_json_output_raises_herdr_error(tmp_path):
    h = _herdr(tmp_path, {}, out="not json")
    with pytest.raises(HerdrError):
        h.list()


def test_send_error_carries_hc_message(tmp_path):
    err = json.dumps({"error": {"hint": "h", "kind": "not_found", "message": 'no terminal "nosuch"'}})
    h = _herdr(tmp_path, {}, rc=3, out=err)
    with pytest.raises(HerdrError) as ei:
        h.send("nosuch", "hi")
    assert 'no terminal "nosuch"' in str(ei.value) and "not_found" in str(ei.value)


def test_resolve_ambiguous_raises_and_is_running(tmp_path):
    gets = {"t1": _get("t1", 10), "t2": _get("t2", 11)}
    h = _herdr(tmp_path, gets)
    _pidfile(tmp_path, 10, "S")
    _pidfile(tmp_path, 11, "S")
    with pytest.raises(HerdrError, match=r"2 terminals.*t1, t2"):
        h.resolve("S")
    assert h.is_running("S") is True
    assert h.is_running("nope") is False


def test_timeout_error_hides_argv(tmp_path):
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 90)

    h = Herdr(run=run, sessions_dir=tmp_path)
    with pytest.raises(HerdrError) as ei:
        h.send("t1", "secret message")
    assert str(ei.value) == "hc send timed out"


def test_hc_env_scrubbed_of_slack_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-1")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-1")
    monkeypatch.setenv("PATH", "/usr/bin")
    seen = []

    def run(argv, **kw):
        seen.append(kw["env"])
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    Herdr(run=run, sessions_dir=tmp_path).keys("t1", "1")
    assert "SLACK_BOT_TOKEN" not in seen[0] and "SLACK_APP_TOKEN" not in seen[0]
    assert seen[0]["PATH"] == "/usr/bin"


def _trust_herdr(tmp_path, states):
    """Herdr whose `hc get t9` returns the given statuses in order (last one repeats)."""
    h = _herdr(tmp_path, {})
    seq = list(states)

    def run(argv, **kw):
        h._run.calls.append(argv)
        if argv[:2] == ["hc", "get"]:
            st = seq.pop(0) if len(seq) > 1 else seq[0]
            return subprocess.CompletedProcess(argv, 0, json.dumps(_get("t9", 5, st)), "")
        return subprocess.CompletedProcess(argv, 0, "{}", "")
    h._run = type("R", (), {"calls": [], "__call__": staticmethod(run)})()
    return h


def _keys_calls(h):
    return [c for c in h._run.calls if c[:2] == ["hc", "keys"]]


TRUST = {"state": "blocked", "kind": "permission", "msg": "trust this folder"}


def test_accept_trust_sends_down_enter_once(tmp_path):
    h = _trust_herdr(tmp_path, [None, TRUST])
    slept = []
    assert h.accept_trust("t9", sleep=slept.append) == "accepted"
    assert _keys_calls(h) == [["hc", "keys", "--", "t9", "down", "enter"]]
    assert slept == [2.0]


def test_accept_trust_other_permission_msg_no_keys(tmp_path):
    h = _trust_herdr(tmp_path, [{"state": "blocked", "kind": "permission",
                                 "msg": "approve Bash: rm x"}])
    assert h.accept_trust("t9", sleep=lambda s: None) == "unconfirmed"
    assert _keys_calls(h) == []


def test_accept_trust_working_no_keys(tmp_path):
    h = _trust_herdr(tmp_path, [{"state": "working"}])
    assert h.accept_trust("t9", sleep=lambda s: None) == "not_needed"
    assert _keys_calls(h) == []


def test_accept_trust_timeout_no_keys(tmp_path):
    h = _trust_herdr(tmp_path, [None])
    slept = []
    assert h.accept_trust("t9", timeout=6.0, step=2.0, sleep=slept.append) == "unconfirmed"
    assert _keys_calls(h) == [] and sum(slept) == 6.0


@pytest.mark.parametrize("st", [
    {"state": "blocked", "kind": "question", "msg": "trust this folder"},
    {"state": "blocked", "kind": "permission", "msg": "trust this folder?"},
])
def test_accept_trust_near_misses_no_keys(tmp_path, st):
    h = _trust_herdr(tmp_path, [st])
    assert h.accept_trust("t9", sleep=lambda s: None) == "unconfirmed"
    assert _keys_calls(h) == []


def test_accept_trust_herdr_error_is_unconfirmed(tmp_path):
    h = _herdr(tmp_path, {})  # hc get fails
    assert h.accept_trust("t9", sleep=lambda s: None) == "unconfirmed"


def test_run_claude_timeout_is_uncertain(tmp_path):
    from core.herdr import HerdrLaunchUncertain

    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)
    h = Herdr(run=run, sessions_dir=tmp_path)
    with pytest.raises(HerdrLaunchUncertain):
        h.run_claude("nm", "/w", "u", "p", {})


def test_run_claude_lookup_failure_is_uncertain(tmp_path):
    from core.herdr import HerdrLaunchUncertain
    h = _herdr(tmp_path, {})  # run ok, get fails
    with pytest.raises(HerdrLaunchUncertain):
        h.run_claude("nm", "/w", "u", "p", {})


def test_run_claude_clean_failure_is_plain_error(tmp_path):
    from core.herdr import HerdrLaunchUncertain
    h = _herdr(tmp_path, {}, rc=1)
    with pytest.raises(HerdrError) as ei:
        h.run_claude("nm", "/w", "u", "p", {})
    assert not isinstance(ei.value, HerdrLaunchUncertain)


def test_sessions_maps_terminals_by_session_id(tmp_path):
    _pidfile(tmp_path, 100, "s-a")
    _pidfile(tmp_path, 200, "s-b")
    h = _herdr(tmp_path, {"t1": _get("t1", 100), "t2": _get("t2", 200), "t3": _get("t3", None)})
    m = h.sessions(h.list())
    assert {k: [t.address for t in v] for k, v in m.items()} == {"s-a": ["t1"], "s-b": ["t2"]}


def test_error_as_plain_string_is_reported(tmp_path):
    h = _herdr(tmp_path, {}, rc=2, out=json.dumps({"error": "terminal is gone"}))
    with pytest.raises(HerdrError) as ei:
        h.send("t1", "hi")
    assert str(ei.value) == "hc send exited 2: terminal is gone"
