"""Decide what a Slack reply in a session thread does: type it into the session's
herdr terminal, press a key for a blocked dialog, or run a !command. Pure logic over
an injected Herdr and watchlist factory; bot.py applies the returned Reply to Slack."""
import contextlib
import logging
import re
import shlex
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import config
from core.herdr import Herdr, HerdrError, HerdrLaunchUncertain, HerdrTimeout
from core.watchlist import Watchlist

log = logging.getLogger("orby.router")

ACK = "white_check_mark"
ACCEPTED = {
    "permission": "`approve` (tool permission prompts only), `reject`, or a digit 1-9",
    "question": "a digit 1-9",
    "auth": "nothing (sign in at the terminal)",
}


@dataclass
class Reply:
    react: str | None = None
    text: str | None = None


DM_SESSION_INSTRUCTIONS = (
    "[Started from {owner}'s Slack DM to Orby. They are reading on Slack, not at this "
    "terminal. Your final message of each turn is posted to them in full, and their Slack "
    "replies arrive here as normal typed input from them. To send them something before your "
    'turn ends, run: {say_cmd} -- "<text>". Keep final messages short enough to read on a phone.]'
)


HELP_TEXT = (
    "*Orby commands*\n"
    "*In the DM (top level)*\n"
    "\u2022 any message \u2014 start a new Claude Code session; its replies come back in the thread\n"
    "\u2022 `!sessions` \u2014 list sessions with a link to each thread\n"
    "\u2022 `!to <session-name> <message>` \u2014 send a message into a session\n"
    "\u2022 `!help` \u2014 this list\n"
    "*In a session's thread*\n"
    "\u2022 any message \u2014 typed into that session\n"
    "\u2022 `!screen` \u2014 show the terminal now\n"
    "\u2022 `!status` \u2014 name, state and folder\n"
    "\u2022 `!stop` \u2014 interrupt it\n"
    "\u2022 `!kill` \u2014 close it (sessions Orby started only)\n"
    "\u2022 `approve` / `reject` / a number \u2014 answer a permission dialog\n"
    "\u2022 `!help` \u2014 this list\n"
    "A \u2705 means delivered. No \u2705 means it was not delivered: send it again."
)


def _is_help(text: str) -> bool:
    return text.strip().lower() == "!help"


def say_cmd() -> str:
    """Command a session runs to message its owner; must equal the rendered slash-command text."""
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(config.ORBY_DIR / 'watch.py'))} say"


EMPTY = Reply(text="Nothing to send (empty message).")
COMMANDS = ("!screen", "!stop", "!status", "!kill")
LOCKFREE = ("!screen", "!stop", "!status")
MAX_PROMPT_BYTES = 100_000
MAX_SESSION_LINES = 30
SENDABLE = ("idle", "working", "done", "error")


def thread_link(workspace_url, channel, thread_ts) -> str | None:
    """Slack mrkdwn link to a DM thread's root message, or None if any part is missing."""
    if not (workspace_url and channel and thread_ts):
        return None
    return (f"<{workspace_url.rstrip('/')}/archives/{channel}/"
            f"p{str(thread_ts).replace('.', '')}|thread>")


def _code(text: str) -> str:
    text = text.rstrip()[-3000:].replace("```", "'''")
    return f"```\n{text}\n```"


def _slug_name(text: str, taken: set[str]) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", text.lower()).split()[:4]
    base = ("orby-" + "-".join(words)) if words else "orby-session"
    if base == "orby-test" or base.startswith("orby-test-"):
        base = "orby-dm-" + base[len("orby-"):]  # orby-test-* is the uncapped scratch namespace
    base = base[:32].rstrip("-")
    name, n = base, 2
    while name in taken:
        suffix = f"-{n}"
        name = base[:32 - len(suffix)].rstrip("-") + suffix
        n += 1
    return name


def _err(e: Exception) -> str:
    return str(e)[:500]


def _dialog(term) -> str:
    return (term.msg or "a dialog")[:300]


class Router:
    def __init__(self, herdr: Herdr, watchlist_factory: Callable[[], Watchlist], cfg: dict):
        self.herdr = herdr
        self.watchlist_factory = watchlist_factory
        self.cfg = cfg
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._start_lock = threading.Lock()

    def _owner(self) -> str:
        return self.cfg.get("owner_name") or "the owner"

    def _dm_instructions(self) -> str:
        return DM_SESSION_INSTRUCTIONS.format(owner=self._owner(), say_cmd=say_cmd())

    def _lock_for(self, session_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(session_id, threading.Lock())

    def handle_top_level(self, channel: str, ts: str, text: str, file_paths: list[str]) -> Reply:
        if not text.strip() and not file_paths:
            return EMPTY
        if _is_help(text):
            return Reply(text=HELP_TEXT)
        if text.strip().lower() == "!sessions":
            return self._sessions()
        if re.match(r"!to(\s|$)", text.strip(), re.IGNORECASE):
            return self._to(text.strip()[3:].lstrip(), file_paths)
        if text.strip().startswith("!"):
            return Reply(text="Unknown command.\n" + HELP_TEXT)
        body = "\n".join([f"[Uploaded file: {p}]" for p in file_paths] + ([text] if text else []))
        prompt = f"{body}\n\n{self._dm_instructions()}"
        if text.startswith("-"):
            prompt = f"Message from {self._owner()}: {prompt}"
        if len(prompt.encode()) > MAX_PROMPT_BYTES:
            return Reply(text="Too long to start a session from - send it as a file attachment.")
        cwd = self.cfg["default_cwd"]
        session_id = str(uuid.uuid4())
        with self._start_lock:  # cap check through launch is one critical section
            try:
                terminals = self.herdr.list()
            except HerdrError as e:
                return Reply(text=f"Couldn't start: {_err(e)}")
            mine = [t for t in terminals if (t.name or "").startswith("orby-")
                    and not (t.name or "").startswith("orby-test-")]
            working = [t for t in mine if t.state == "working"]
            if len(working) >= self.cfg["max_working"] or len(mine) >= self.cfg["max_open"]:
                listing = "\n".join(f"- {t.name}: {t.state}" for t in mine)
                return Reply(text=f"Too many sessions ({len(working)} working, {len(mine)} open; "
                                  f"limits {self.cfg['max_working']} working, "
                                  f"{self.cfg['max_open']} open).\n"
                                  f"{listing}\nReply !kill in a session's thread to end it.")
            workspace = (self.cfg.get("herdr_workspace") or "").lower()
            space = (next((t.labels.get("herdr.space") for t in terminals
                           if t.labels.get("where", "").lower().startswith(workspace)
                           and t.labels.get("herdr.space")), None) if workspace else None
                     ) or self.cfg.get("herdr_space")
            labels = {"herdr.space": space} if space else {}
            labels["orby.sid"] = session_id  # ties the terminal to this entry (see _dm_terminal)
            watchlist = self.watchlist_factory()
            held = {e.get("session_name") for e in watchlist.entries.values()}
            name = _slug_name(text, {t.name for t in terminals if t.name} | held)
            watchlist.set(
                session_id, {"dm_channel": channel, "thread_ts": ts, "session_name": name,
                             "cwd": cwd, "origin": "dm", "label": None, "repo": None,
                             "branch": None})
            try:
                term = self.herdr.run_claude(name, cwd, session_id, prompt, labels)
            except HerdrLaunchUncertain:
                return Reply(text="May have started (couldn't confirm) - "
                                  "check !sessions before resending.")
            except HerdrError as e:
                self.watchlist_factory().remove(session_id)
                return Reply(text=f"Couldn't start: {_err(e)}")
        trust = self.herdr.accept_trust(term.address)
        configured = self.cfg.get("herdr_workspace") or self.cfg.get("herdr_space")
        note = "\nNote: started outside the Orby workspace." if configured and not space else ""
        if trust == "unconfirmed":
            note += (" Note: couldn't confirm the folder-trust prompt was accepted - "
                     "check !screen.")
        return Reply(react="rocket",
                     text=f"Started `{name}` — replies here go to it. `!kill` ends it.{note}")

    def _sessions(self) -> Reply:
        entries = self.watchlist_factory().entries
        try:
            terminals = self.herdr.list()
            running = self.herdr.sessions(terminals)
        except HerdrError as e:
            return Reply(text=f"Couldn't list sessions: {_err(e)}")
        lines = []
        for sid, e in entries.items():
            terms = running.get(sid, [])
            state = ("not running" if not terms else terms[0].state if len(terms) == 1
                     else f"unknown ({len(terms)} terminals)")
            label = e.get("session_name") or e.get("label") or e.get("repo") or sid
            line = f"{label}: {state} — {e.get('cwd')}"
            link = self._link(e)
            lines.append(f"{line} — {link}" if link else line)
        named = {e.get("session_name") for e in entries.values()}
        lines += [f"{t.name} — {t.state} (no thread)" for t in terminals
                  if (t.name or "").startswith("orby-") and not t.name.startswith("orby-test-")
                  and t.name not in named]
        if not lines:
            return Reply(text="No watched sessions.")
        if len(lines) > MAX_SESSION_LINES:
            lines = lines[:MAX_SESSION_LINES] + [f"…and {len(lines) - MAX_SESSION_LINES} more"]
        return Reply(text="\n".join(lines))

    def _link(self, entry) -> str | None:
        return thread_link(self.cfg.get("workspace_url"), entry.get("dm_channel"),
                           entry.get("thread_ts"))

    def _to(self, rest: str, file_paths: list[str]) -> Reply:
        usage = Reply(text="Usage: !to <session-name> <message>")
        parts = rest.split(None, 1)
        if len(parts) < 2:
            return usage
        name, message = parts
        watchlist = self.watchlist_factory()
        named = [((e.get("session_name") or e.get("label") or ""), sid, e)
                 for sid, e in watchlist.entries.items()]
        named = [m for m in named if m[0]]
        want = name.lower()
        hits = [m for m in named if m[0].lower() == want] or \
               [m for m in named if m[0].lower().startswith(want)]
        if not hits:
            return Reply(text=f"No session named '{name}'. Try !sessions.")
        if len(hits) > 1:
            return Reply(text=f"Several sessions match '{name}': "
                              f"{', '.join(m[0] for m in hits[:10])}")
        label, session_id, entry = hits[0]
        result = self._deliver(session_id, entry, watchlist, message, file_paths)
        link = self._link(entry)
        if result.react == ACK and not result.text:
            return Reply(react=ACK, text=f"Sent to {label}" + (f" - {link}" if link else ""))
        text = result.text or ""
        if not result.react:
            text = f"{label}:{chr(10) if text.startswith('```') else ' '}{text}"
        return Reply(react=result.react, text=f"{text}\n{link}" if link else text)

    def handle_thread_reply(self, channel: str, thread_ts: str, text: str,
                            file_paths: list[str]) -> Reply:
        if not text.strip() and not file_paths:
            return EMPTY
        if _is_help(text):
            return Reply(text=HELP_TEXT)
        watchlist = self.watchlist_factory()
        found = watchlist.find_by_thread(channel, thread_ts)
        if not found:
            return Reply(text="This thread isn't tied to a session.")
        session_id, entry = found
        return self._deliver(session_id, entry, watchlist, text, file_paths)

    def _deliver(self, session_id, entry, watchlist, text: str, file_paths: list[str]) -> Reply:
        lock = (contextlib.nullcontext() if text.strip().lower() in LOCKFREE
                else self._lock_for(session_id))
        with lock:
            try:
                return self._handle(session_id, entry, watchlist, text, file_paths)
            except HerdrTimeout as e:
                if getattr(e, "sending", False):
                    return Reply(text="May not have been delivered (timed out) - "
                                      "check with !screen before resending.")
                return Reply(text=f"Not delivered: {_err(e)}")
            except HerdrError as e:
                return Reply(text=f"Not delivered: {_err(e)}")

    def _dm_terminal(self, session_id, entry):
        """The one live terminal named exactly this DM session's `orby-*` name AND
        labelled with its session id at launch: reaches a session still on the trust
        prompt or just launched, before its id resolves, and never another session
        that later took the same name."""
        name = entry.get("session_name") or ""
        if entry.get("origin") != "dm" or not name.startswith("orby-"):
            return None
        found = [t for t in self.herdr.list()
                 if t.name == name and t.labels.get("orby.sid") == session_id]
        return found[0] if len(found) == 1 else None

    def _handle(self, session_id, entry, watchlist, text, file_paths) -> Reply:
        term = self.herdr.resolve(session_id)
        resolved = term is not None
        if not resolved:
            term = self._dm_terminal(session_id, entry)
        if term is None:
            return Reply(text="That session isn't running. Resume it with: "
                              f"cd {shlex.quote(str(entry.get('cwd')))} && claude --resume {session_id}")
        cmd = text.strip().lower()
        if cmd in COMMANDS:
            return self._command(cmd, term, session_id, entry)
        if text.strip().startswith("!"):
            return Reply(text="Unknown command.\n" + HELP_TEXT)
        if term.state == "blocked":
            return self._blocked(term, text)
        if not resolved:  # free text only goes to a terminal proven to run this session
            return Reply(text=f"`{term.name}` isn't ready for messages yet ({term.state}); "
                              "not typed. Check !screen, then resend.")
        if term.state not in SENDABLE:
            return Reply(text="Can't tell what that terminal is doing; not typed.")
        body = "\n".join([f"[Uploaded file: {p}]" for p in file_paths] + ([text] if text else []))
        try:
            self.herdr.send(term.address, body)
        except HerdrTimeout as e:
            e.sending = True
            raise
        return Reply(react=ACK)

    def _command(self, cmd, term, session_id, entry) -> Reply:
        if cmd == "!screen":
            return Reply(text=_code(self.herdr.read_tail(term.address)))
        if cmd == "!stop":
            self.herdr.interrupt(term.address)
            return Reply(react=ACK)
        if cmd == "!status":
            return Reply(text=f"{entry.get('session_name')}: {term.state}\ncwd: {entry.get('cwd')}")
        if not (entry.get("origin") == "dm" and term.name
                and term.name == entry.get("session_name") and term.name.startswith("orby-")):
            return Reply(text="I only kill terminals I started from a DM. This one was "
                              "hand-started, so close it in herdr yourself.")
        self.herdr.kill(term.address)
        try:
            self.herdr.rm(term.address)  # kill leaves a --keep terminal listed as finished
        except HerdrError as e:
            log.warning("hc rm after kill failed for %s: %s", term.address, _err(e))
        self.watchlist_factory().remove(session_id)
        return Reply(text="Session killed.")

    def _blocked(self, term, text: str) -> Reply:
        kind = term.blocked_kind
        answer = text.strip().lower()
        key = None
        hint = f"Accepted replies: {ACCEPTED.get(kind, 'nothing')}."
        if kind == "permission":
            if answer == "approve":
                # "1" is "Yes" only on a tool-permission dialog ("approve Bash: ...");
                # on others (e.g. "trust this folder") the owner picks the digit.
                if (term.msg or "").startswith("approve "):
                    key = "1"
                else:
                    hint = ("`approve` only answers tool permission prompts. Check `!screen` "
                            "and answer with the option's digit.")
            elif answer == "reject":
                key = "esc"
        if kind in ("permission", "question") and len(answer) == 1 and answer in "123456789":
            key = answer
        if key is not None:
            self.herdr.keys(term.address, key)
            return Reply(react=ACK, text=f"Pressed {key} on: {_dialog(term)}")
        tail = self.herdr.read_tail(term.address)
        return Reply(text=f"Blocked on {kind}: {_dialog(term)}\n{_code(tail)}\n"
                          f"Nothing typed. {hint}")
