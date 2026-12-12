#!/usr/bin/env python3
"""Orby watch CLI — enroll the current Claude Code session for push notifications.

Invoked from inside a session (via the /watch and /unwatch slash commands):

  ~/.orby/.venv/bin/python3 ~/.orby/watch.py enroll --label "flaky-test-fix"
  ~/.orby/.venv/bin/python3 ~/.orby/watch.py quiet on|off
  ~/.orby/.venv/bin/python3 ~/.orby/watch.py say -- "message"
  ~/.orby/.venv/bin/python3 ~/.orby/watch.py unwatch
  ~/.orby/.venv/bin/python3 ~/.orby/watch.py list
  ~/.orby/.venv/bin/python3 ~/.orby/watch.py install-commands [--dest DIR] [--force]

Reads CLAUDE_CODE_SESSION_ID from the environment (set by Claude Code in every
session shell), opens the notify user's DM, posts the thread-root message, and
records the mapping in ~/.orby/watch.json for hooks/notify.py to use.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ORBY_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ORBY_ROOT))

import config
from config import load_config
from core.slack import post_message, slack_api
from core.watchlist import Watchlist

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"


def _session_id() -> str:
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not sid:
        sys.exit("ERROR: CLAUDE_CODE_SESSION_ID not set — run from inside a Claude Code session.")
    return sid


def _git_info(cwd: str) -> tuple[str | None, str | None]:
    """Best-effort (repo_name, branch) for the watch label. (None, None) outside git."""

    def run(*args):
        try:
            r = subprocess.run(["git", "-C", cwd, *args],
                               capture_output=True, text=True, timeout=5)
            return r.stdout.strip() or None if r.returncode == 0 else None
        except Exception:
            return None

    toplevel = run("rev-parse", "--show-toplevel")
    repo = Path(toplevel).name if toplevel else None
    branch = run("branch", "--show-current")
    return repo, branch


def _session_title(session_id: str) -> str | None:
    """Session name set via /rename — the last custom-title entry in the session transcript."""
    for path in CLAUDE_PROJECTS_DIR.glob(f"*/{session_id}.jsonl"):
        title = None
        try:
            for line in path.read_text().splitlines():
                if '"customTitle"' in line:
                    try:
                        title = json.loads(line).get("customTitle") or title
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return None
        return title
    return None


def _create_watch(sid: str, wl: Watchlist, label: str | None) -> tuple[dict, str, Path]:
    """Open the DM, post the thread root, record the entry. Returns (entry, target, status_dir)."""
    cfg = load_config()
    user = cfg.get("notify_user")
    if not user:
        sys.exit("ERROR: ORBY_NOTIFY_USER not set in ~/.orby/config.env")
    token = cfg["slack_bot_token"]

    resp = slack_api("conversations.open", {"users": user}, token)
    if not resp.get("ok"):
        sys.exit(f"ERROR: conversations.open failed: {resp.get('error')}")
    channel = resp["channel"]["id"]

    cwd = os.getcwd()
    repo, branch = _git_info(cwd)
    name = label or _session_title(sid)  # explicit label wins, else the /rename session name
    where = f"{repo} @ `{branch}`" if repo and branch else f"`{cwd}`"
    if name:
        target = f"*{name}* — {where}"
    else:
        target = f"*{repo}* @ `{branch}`" if repo and branch else f"`{cwd}`"
    text = f"👀 Watching {target}"
    resp = post_message(token, channel, text)
    if not resp.get("ok"):
        sys.exit(f"ERROR: chat.postMessage failed: {resp.get('error')}")

    status_dir = wl.path.parent / "status"
    status_dir.mkdir(exist_ok=True)
    entry = {
        "label": label,
        "session_name": name,
        "repo": repo,
        "branch": branch,
        "cwd": cwd,
        "dm_channel": channel,
        "thread_ts": resp["ts"],
    }
    wl.set(sid, entry)
    return entry, target, status_dir


def enroll(label: str | None, quiet: bool = False):
    sid = _session_id()
    wl = Watchlist()
    if wl.get(sid):
        print(f"Already watching session {sid[:8]}. Use `unwatch` first to re-enroll.")
        return
    _, target, status_dir = _create_watch(sid, wl, label)
    if quiet:
        wl.update(sid, quiet=True)
    print(
        f"Watching session {sid} ({target}).\n"
        f"Slack pings will thread under the DM root message.\n"
        f"Sentinel path for status updates: {status_dir / (sid + '.json')}"
    )
    if quiet:
        print("Quiet: only sentinel pings and decisions will post.")


def quiet(mode: str):
    """Flip quiet mode on this session's existing watch (the thread is kept)."""
    sid = _session_id()
    wl = Watchlist()
    if not wl.get(sid):
        print("ERROR: this session is not being watched; run /watch first.", file=sys.stderr)
        sys.exit(1)
    wl.update(sid, quiet=(mode == "on"))
    print(f"Quiet mode {mode} for session {sid[:8]}.")


def _parse_slash_args(raw: str) -> tuple[str | None, bool]:
    """/watch's raw $ARGUMENTS: an optional leading --quiet token, then the label."""
    raw = raw.strip()
    head, _, rest = raw.partition(" ")
    if head == "--quiet":
        return rest.strip() or None, True
    return raw or None, False


def say(text: str):
    """Post text to this session's Slack thread, enrolling the session first if needed."""
    sid = _session_id()
    wl = Watchlist()
    entry = wl.get(sid)
    if not entry:
        entry, _, _ = _create_watch(sid, wl, None)
    resp = post_message(load_config()["slack_bot_token"], entry["dm_channel"], text,
                        thread_ts=entry["thread_ts"])
    if not resp.get("ok"):
        sys.exit(f"ERROR: chat.postMessage failed: {resp.get('error')}")
    print("posted")


def unwatch():
    sid = _session_id()
    wl = Watchlist()
    entry = wl.get(sid)
    if not entry:
        print("This session is not being watched.")
        return
    cfg = load_config()
    resp = post_message(cfg["slack_bot_token"], entry["dm_channel"],
                        "🛑 Stopped watching", thread_ts=entry["thread_ts"])
    if not resp.get("ok"):
        print(f"WARNING: could not post to Slack thread: {resp.get('error')}")
    wl.remove(sid)
    print(f"Stopped watching session {sid[:8]}.")


def list_watches():
    wl = Watchlist()
    if not wl.entries:
        print("No watched sessions.")
        return
    for sid, e in wl.entries.items():
        where = e.get("repo") or e.get("cwd") or "?"
        print(f"{sid[:8]}  {where} @ {e.get('branch') or '-'}  {e.get('label') or e.get('session_name') or ''}")


def install_commands(dest: Path, force: bool) -> int:
    """Render commands/*.md.tmpl into dest (atomic). Returns the exit code."""
    rendered = {}
    for name in ("watch", "unwatch"):
        text = (ORBY_ROOT / "commands" / f"{name}.md.tmpl").read_text()
        rendered[name] = (text.replace("{{PYTHON}} {{ORBY_DIR}}/watch.py",
                                   f"{shlex.quote(sys.executable)} "
                                   f"{shlex.quote(str(config.ORBY_DIR / 'watch.py'))}"))
    dest.mkdir(parents=True, exist_ok=True)
    differing = []
    for name, text in rendered.items():
        target = dest / f"{name}.md"
        if not target.is_symlink() and target.exists():
            if target.read_text() == text:
                print(f"/{name} already up to date")
                continue
            if not force:
                differing.append(str(target))
                continue
        fd, tmp = tempfile.mkstemp(dir=dest, prefix=f".{name}.")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)  # replaces a symlink itself, never its target
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        print(f"Installed /{name} -> {target}")
    if differing:
        print("Different content, not overwritten (re-run with --force): " + ", ".join(differing))
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description="Orby watch — Slack pings when this session is ready")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_enroll = sub.add_parser("enroll", help="watch the current session")
    p_enroll.add_argument("--label", default=None, help="short human label for the watch thread")
    p_enroll.add_argument("--quiet", action="store_true", help="post only sentinel pings and decisions")
    p_enroll.add_argument("--args", default=None, help="raw /watch arguments: [--quiet] [label]")
    p_quiet = sub.add_parser("quiet", help="turn quiet mode on or off for this session")
    p_quiet.add_argument("mode", choices=["on", "off"])
    p_say = sub.add_parser("say", help="post a message to this session's Slack thread")
    p_say.add_argument("text", help="message text (use `--` before text starting with `-`)")
    sub.add_parser("unwatch", help="stop watching the current session")
    sub.add_parser("list", help="show watched sessions")
    p_inst = sub.add_parser("install-commands", help="write the /watch and /unwatch slash commands")
    p_inst.add_argument("--dest", type=Path, default=Path.home() / ".claude" / "commands")
    p_inst.add_argument("--force", action="store_true", help="overwrite differing files")
    args = parser.parse_args()

    if args.cmd == "enroll":
        if args.args is not None:
            label, quiet_flag = _parse_slash_args(args.args)
            enroll(label, quiet=quiet_flag)
        elif args.quiet:
            enroll(args.label or None, quiet=True)
        else:
            enroll(args.label or None)  # "" (empty $ARGUMENTS) → None
    elif args.cmd == "quiet":
        quiet(args.mode)
    elif args.cmd == "say":
        say(args.text)
    elif args.cmd == "unwatch":
        unwatch()
    elif args.cmd == "install-commands":
        sys.exit(install_commands(args.dest, args.force))
    else:
        list_watches()


if __name__ == "__main__":
    main()
