#!/usr/bin/env python3
"""Claude Code hook script - forwards activity to Slack.

Called by Claude Code's hook system via ~/.claude/settings.json.
Reads hook JSON from stdin and, if the session is on the watchlist,
posts an update to its Slack thread.

Usage in hooks config:
  "command": "~/.orby/.venv/bin/python3 ~/.orby/hooks/notify.py --event Stop"

This script is fire-and-forget (async hooks with 5s timeout).
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Add orby root to path for imports
ORBY_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ORBY_DIR))

from config import load_config
from core.watchlist import Watchlist


def _get_last_response(transcript_path: str) -> str | None:
    """Extract the last assistant text response from the session transcript."""
    if not transcript_path:
        return None
    path = Path(transcript_path)
    if not path.exists():
        return None

    # Read JSONL from the end, find the last assistant message with text
    last_text = None
    try:
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "assistant":
                # Extract text blocks from content
                parts = []
                for block in msg.get("message", {}).get("content", []):
                    if isinstance(block, dict) and block.get("type") == "text":
                        parts.append(block.get("text", ""))
                if parts:
                    last_text = "".join(parts)
    except Exception:
        return None
    return last_text


LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3
MAX_DM_CHUNKS = 8
TRUNCATED = "\n…(truncated; ask me for the rest)"


def _rotate_log(path: Path):
    """Size-checked rename rotation; concurrent hook processes may race, so never raise."""
    try:
        if path.stat().st_size <= LOG_MAX_BYTES:
            return
        for i in range(LOG_BACKUPS, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.name}.{i - 1}")
            try:
                os.replace(src, path.with_name(f"{path.name}.{i}"))
            except OSError:
                pass  # another process already moved it
    except OSError:
        pass


def _log(msg: str):
    """Append to hook debug log (rotated at 5 MB, 3 backups)."""
    try:
        log_path = ORBY_DIR / "hooks.log"
        _rotate_log(log_path)
        with open(log_path, "a") as f:
            f.write(f"{msg}\n")
    except Exception:
        pass


def _log_push(event: str, resp: dict):
    """Status only: Slack's response body echoes the posted message text."""
    _log(f"  push[{event}]: ok={bool(resp.get('ok'))} error={resp.get('error') or '-'}")


def _extract_stop_text(hook_data: dict) -> str | None:
    """Pull Claude's final message for a Stop event (hook field, then transcript)."""
    last_msg = hook_data.get("last_assistant_message")
    text = None
    if last_msg:
        if isinstance(last_msg, str):
            text = last_msg
        elif isinstance(last_msg, dict):
            parts = [b.get("text", "") for b in last_msg.get("content", [])
                     if isinstance(b, dict) and b.get("type") == "text"]
            text = "".join(parts) if parts else str(last_msg)
        else:
            text = str(last_msg)
    if not text:
        text = _get_last_response(hook_data.get("transcript_path"))
    return text


def _handle_push(event: str, hook_data: dict, session_id: str,
                 entry: dict, watchlist: Watchlist, bot_token: str):
    """Push-mode notification for a watched session (one-way, thread-per-session)."""
    # Imported here, not at module load: this hook runs on every tool call of every
    # session, and only watched sessions get this far.
    from core.classify import classify_stop
    from core.slack import post_message
    from formatter import SLACK_MSG_LIMIT, split_message

    dm = entry.get("origin") == "dm"
    quiet = bool(entry.get("quiet"))
    if event == "Stop":
        last = None if quiet else _extract_stop_text(hook_data)  # quiet never uses the message
        if quiet:
            text = classify_stop(session_id, last, sentinel_only=True)
            if text is None:
                watchlist.touch(session_id)  # no post, but keep a quiet watch from pruning
                return
        elif dm and last:
            # DM sessions are conversations: post the whole reply (bounded), not a one-liner
            chunks = split_message(last)
            if len(chunks) > MAX_DM_CHUNKS:
                chunks = chunks[:MAX_DM_CHUNKS]
                chunks[-1] = chunks[-1][:SLACK_MSG_LIMIT - len(TRUNCATED)] + TRUNCATED
            for chunk in chunks:
                resp = post_message(bot_token, entry["dm_channel"], chunk,
                                    thread_ts=entry["thread_ts"])
                _log_push(event, resp)
            watchlist.touch(session_id)
            return
        else:
            text = classify_stop(session_id, last)
    elif event == "Notification":
        msg = (hook_data.get("message") or "").strip()
        ntype = hook_data.get("notification_type")
        idle = ntype == "idle_prompt" if ntype else "waiting for your input" in msg
        if idle and (dm or quiet):
            return  # DM: the full reply was already posted on Stop; quiet: idle is noise
        text = "⏸️ *Needs input*" + (f" — {msg[:500]}" if msg else "")
    elif event == "SessionEnd":
        text = "🏁 Session ended"
    else:
        return  # watched sessions stay quiet during work (PreToolUse etc.)

    resp = post_message(bot_token, entry["dm_channel"], text, thread_ts=entry["thread_ts"])
    _log_push(event, resp)
    watchlist.touch(session_id)  # entries outlive the process: thread replies can resume it


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    args = parser.parse_args()

    _log(f"--- Hook fired: {args.event}")

    # Read hook input from stdin
    try:
        hook_data = json.load(sys.stdin)
    except (json.JSONDecodeError, EOFError):
        hook_data = {}

    _log(f"  hook_data keys: {list(hook_data.keys())}")
    _log(f"  hook session_id: {hook_data.get('session_id', 'NONE')}")

    # Only sessions enrolled via watch.py (/watch) are forwarded.
    push_sid = hook_data.get("session_id")
    if push_sid:
        try:
            watchlist = Watchlist()
            entry = watchlist.get(push_sid)
        except Exception as e:
            _log(f"  watchlist error: {e}")
            entry = None  # watchlist unreadable → can't know if watched
        if entry:
            try:
                cfg = load_config()
                _handle_push(args.event, hook_data, push_sid, entry, watchlist,
                             cfg["slack_bot_token"])
            except Exception as e:
                _log(f"  push error: {e}")
            return


if __name__ == "__main__":
    main()
