"""Thin wrapper over the herdr `hc` CLI: list terminals, find the one running a
Claude session, and type into it. Slack text only ever travels as one argv element."""
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path


class HerdrError(Exception):
    pass


class HerdrTimeout(HerdrError):
    pass


class HerdrLaunchUncertain(HerdrError):
    """hc run may have started the session but we could not confirm it."""


@dataclass
class Terminal:
    address: str
    name: str | None
    pid: int | None
    state: str
    blocked_kind: str | None
    labels: dict = field(default_factory=dict)
    msg: str | None = None


def _proc_start(pid: int) -> str | None:
    """Field 22 of /proc/<pid>/stat (start time in ticks); None if the pid is gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # comm (field 2) may contain spaces/parens; fields resume after the last ")"
    return stat.rsplit(")", 1)[1].split()[19]


class Herdr:
    def __init__(self, run=subprocess.run, sessions_dir=Path.home() / ".claude/sessions",
                 proc_start=_proc_start):
        self._run = run
        self._sessions_dir = Path(sessions_dir)
        self._proc_start = proc_start

    def _hc(self, *args: str, timeout: int = 30) -> str:
        env = {k: v for k, v in os.environ.items()
               if k not in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")}
        try:
            r = self._run(["hc", *args], capture_output=True, text=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            raise HerdrTimeout(f"hc {args[0]} timed out") from None
        except OSError as e:
            raise HerdrError(f"hc {args[0]} failed: {type(e).__name__}") from e
        if r.returncode != 0:
            raise HerdrError(f"hc {args[0]} exited {r.returncode}: {self._failure_text(r)}")
        return r.stdout

    @staticmethod
    def _failure_text(r) -> str:
        """hc's `error.message` (and kind) when it printed its JSON error, else raw output."""
        for raw in (r.stdout, r.stderr):
            try:
                err = json.loads(raw)["error"]
                if isinstance(err, str):
                    return err
                return f"{err['message']} ({err['kind']})" if err.get("kind") else err["message"]
            except (ValueError, TypeError, KeyError):
                continue
        return (r.stderr or r.stdout or "").strip()

    def _json(self, *args: str, timeout: int = 30):
        out = self._hc(*args, timeout=timeout)
        try:
            return json.loads(out)
        except ValueError as e:
            raise HerdrError(f"hc {args[0]} returned non-JSON output: {out[:200]!r}") from e

    def _terminal(self, d: dict) -> Terminal:
        status = d.get("status") or {}
        fg = d.get("foreground") or {}
        return Terminal(
            address=d["address"],
            name=d.get("name"),
            pid=fg.get("pid"),
            state=status.get("state") or "unknown",
            blocked_kind=status.get("kind"),
            labels=d.get("labels") or {},
            msg=status.get("msg"),
        )

    def _get(self, target: str) -> Terminal:
        return self._terminal(self._json("get", "--json", "--", target))

    def list(self) -> list[Terminal]:
        listing = self._json("ls", "--json")
        terminals = []
        for t in listing.get("terminals", []):
            if t.get("state") != "live":
                continue
            try:
                terminals.append(self._get(t["address"]))
            except HerdrError:
                continue  # exited between ls and get
        return terminals

    def _session_id_of(self, pid: int) -> str | None:
        try:
            info = json.loads((self._sessions_dir / f"{pid}.json").read_text())
        except (OSError, ValueError):
            return None
        if str(info.get("procStart")) != self._proc_start(pid):
            return None  # pid reused by another process
        return info.get("sessionId")

    def _matches(self, session_id: str) -> "list[Terminal]":
        return [t for t in self.list()
                if t.pid is not None and self._session_id_of(t.pid) == session_id]

    def resolve(self, session_id: str) -> Terminal | None:
        found = self._matches(session_id)
        if len(found) > 1:
            addrs = ", ".join(t.address for t in found)
            raise HerdrError(f"{len(found)} terminals are running this session ({addrs}); close one")
        return found[0] if found else None

    def is_running(self, session_id: str) -> bool:
        return bool(self._matches(session_id))

    def send(self, address: str, text: str) -> None:
        # hc send can wait up to 60 s for a person's unfinished draft
        self._hc("send", "--json", "--", address, text, timeout=90)

    def keys(self, address: str, *keys: str) -> None:
        self._hc("keys", "--", address, *keys)

    def read_tail(self, address: str, lines: int = 30) -> str:
        return self._hc("read", "--lines", str(lines), "--", address)

    def interrupt(self, address: str) -> None:
        self._hc("interrupt", "--", address, timeout=20)

    def kill(self, address: str) -> None:
        self._hc("kill", "--", address)

    def rm(self, address: str) -> None:
        """Remove a terminal; `hc kill` leaves a --keep terminal listed as finished."""
        self._hc("rm", "--", address)

    def run_claude(self, name: str, cwd: str, session_id: str, prompt: str,
                   labels: dict) -> Terminal:
        label_args = [a for k, v in labels.items() for a in ("--label", f"{k}={v}")]
        # herdr starts programs with its own PATH, which may not have claude on it;
        # a login shell gives the session the same environment as a hand-opened terminal.
        shell = os.environ.get("SHELL")
        claude = [shell, "-lic", 'exec claude "$@"', "claude"] if shell else ["claude"]
        try:
            self._hc("run", "--bg", "--keep", "--no-parent", "--name", name, "--cwd", cwd,
                     *label_args, "--", *claude, "--session-id", session_id, "--name", name,
                     "--permission-mode", "auto", prompt)
        except HerdrTimeout as e:
            raise HerdrLaunchUncertain(str(e)) from e
        try:
            return self._get(name)
        except HerdrError as e:
            raise HerdrLaunchUncertain(f"started but lookup failed: {e}") from e

    def sessions(self, terminals: "list[Terminal]") -> "dict[str, list[Terminal]]":
        """Map session id -> terminals running it, from an already-fetched listing."""
        found: dict[str, list[Terminal]] = {}
        for t in terminals:
            sid = self._session_id_of(t.pid) if t.pid is not None else None
            if sid:
                found.setdefault(sid, []).append(t)
        return found

    def accept_trust(self, address: str, timeout: float = 30.0, step: float = 2.0,
                     sleep=time.sleep) -> str:
        """Answer "trust this folder" on a just-launched terminal (default choice is
        "No, exit", so press down+enter). Returns "accepted", "not_needed" (terminal is
        working/idle/done) or "unconfirmed". Polls only while the state is unknown; sends
        keys only for that exact prompt. The one bounded wait loop in the project."""
        waited = 0.0
        try:
            while True:
                t = self._get(address)
                if t.state in ("working", "idle", "done"):
                    return "not_needed"
                if t.state != "unknown":
                    if t.state == "blocked" and t.blocked_kind == "permission" \
                            and t.msg == "trust this folder":
                        self.keys(address, "down", "enter")
                        return "accepted"
                    return "unconfirmed"
                if waited >= timeout:
                    return "unconfirmed"
                sleep(step)
                waited += step
        except HerdrError:
            return "unconfirmed"
