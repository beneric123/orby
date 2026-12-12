#!/usr/bin/env python3
"""Orby: two-way Slack DM bridge to Claude Code sessions (single user).

Acts only on messages from ORBY_NOTIFY_USER in that user's DM with the bot.
Every other event is dropped with a one-line log and no reply.
"""

import asyncio
import logging
import re
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

from slack_bolt.app.async_app import AsyncApp
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

from config import require_bot_config, ORBY_DIR
from core.gate import Dedupe, reason
from core.herdr import Herdr
from core.router import Reply, Router
from core.slacktext import decode
from core.watchlist import Watchlist

# -- Logging ------------------------------------------------------------------

def setup_logging(path: Path):
    """Log to a size-rotated file (5 MB x 3 backups) and stderr (journald)."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    for h in (RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=3),
              logging.StreamHandler(sys.stderr)):
        h.setFormatter(fmt)
        root.addHandler(h)


log = logging.getLogger("orby")

# -- State (populated by main(); nothing connects at import time) --------------

cfg: dict = {}
dm_channel: str = ""
dedupe = Dedupe()
router: Router | None = None


# -- Helpers ------------------------------------------------------------------

def _cleanup_uploads(max_age_hours: int = 24):
    """Delete upload files older than max_age_hours."""
    upload_dir = ORBY_DIR / "uploads"
    if not upload_dir.is_dir():
        return
    cutoff = time.time() - (max_age_hours * 3600)
    removed = 0
    for session_dir in upload_dir.iterdir():
        if not session_dir.is_dir():
            continue
        for f in session_dir.iterdir():
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        # Remove empty session dirs
        if session_dir.is_dir() and not any(session_dir.iterdir()):
            session_dir.rmdir()
    if removed:
        log.info("Cleaned up %d old uploads", removed)


MAX_FILE_BYTES = 20 * 1024 * 1024


async def _read_capped(resp, limit: int) -> bytes:
    """Read the body, stopping after `limit` bytes."""
    data = b""
    while len(data) < limit:
        chunk = await resp.content.read(limit - len(data))
        if not chunk:
            break
        data += chunk
    return data


async def _download_files(files: list[dict], session_key: str) -> tuple[list[str], list[str]]:
    """Download Slack files to ~/.orby/uploads/<session>/<file id>_<name>.
    Returns (local paths, note lines for files skipped as over MAX_FILE_BYTES)."""
    import aiohttp

    safe_key = session_key.replace("/", "_")
    upload_dir = ORBY_DIR / "uploads" / safe_key
    upload_dir.mkdir(parents=True, exist_ok=True)
    paths, notes = [], []

    for f in files:
        url = f.get("url_private_download")
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "files.slack.com":
            log.warning("Skipping file with untrusted host: %s", parsed.hostname)
            continue
        name = Path(f.get("name") or "file").name or "file"
        file_id = re.sub(r"[^A-Za-z0-9]", "", str(f.get("id") or "")) or "file"
        size = f.get("size") or MAX_FILE_BYTES  # unknown size: allow up to the cap
        too_large = f"[Skipped file too large: {name}]"
        if size > MAX_FILE_BYTES:
            log.warning("Skipping file %s: %d bytes is over the %d limit",
                        file_id, size, MAX_FILE_BYTES)
            notes.append(too_large)
            continue
        dest = upload_dir / f"{file_id}_{name}"

        try:
            async with aiohttp.ClientSession() as session:
                headers = {"Authorization": f"Bearer {cfg['slack_bot_token']}"}
                async with session.get(url, headers=headers, allow_redirects=False) as resp:
                    if resp.status == 200:
                        data = await _read_capped(resp, size + 1)
                        if len(data) > size:
                            log.warning("Skipping file %s: body larger than its declared %d bytes",
                                        file_id, size)
                            notes.append(too_large)
                            continue
                        dest.write_bytes(data)
                        paths.append(str(dest))
                        log.info("Downloaded file: %s (%d bytes)", dest.name, len(data))
                    else:
                        log.warning("Failed to download %s: HTTP %d", name, resp.status)
        except Exception as e:
            log.warning("Failed to download %s: %s", name, type(e).__name__)

    return paths, notes


# -- Event handling -----------------------------------------------------------

def _event_text(event: dict, notes: list[str]) -> str:
    """Message text, then each forwarded/attachment's text and from_url (decoded),
    then the skipped-file notes."""
    lines = [decode(event.get("text") or "")]
    for a in event.get("attachments") or []:
        lines += [decode(a.get("text") or ""), a.get("from_url") or ""]
    return "\n".join(line for line in lines + notes if line)


async def _dispatch(event: dict, client, file_paths: list[str], notes: list[str]):
    channel, ts, text = event["channel"], event["ts"], _event_text(event, notes)
    thread_ts = event.get("thread_ts")
    root = thread_ts if thread_ts and thread_ts != ts else ts
    try:
        if root != ts:
            reply = await asyncio.to_thread(
                router.handle_thread_reply, channel, root, text, file_paths)
        else:
            reply = await asyncio.to_thread(
                router.handle_top_level, channel, ts, text, file_paths)
        await _apply_reply(client, channel, ts, root, reply)
    except Exception as e:
        log.exception("dispatch failed for ts=%s", ts)
        try:
            await client.chat_postMessage(
                channel=channel, thread_ts=root, text=f"Orby error: {type(e).__name__}")
        except Exception:
            log.warning("could not post error message")


async def _apply_reply(client, channel: str, ts: str, root: str, reply: Reply):
    if reply.react:
        try:
            await client.reactions_add(channel=channel, timestamp=ts, name=reply.react)
        except Exception as e:
            log.warning("reactions_add failed: %s", type(e).__name__)
            try:
                await client.chat_postMessage(channel=channel, thread_ts=root, text="delivered")
            except Exception as e2:
                log.warning("delivered fallback failed: %s", type(e2).__name__)
    if reply.text:
        await client.chat_postMessage(channel=channel, thread_ts=root, text=reply.text)


def workspace_url_from(auth_response) -> str:
    """The workspace base URL (ends with "/") from an auth.test response, or "" if absent."""
    return auth_response.get("url") or ""


def _build_router() -> Router:
    herdr = Herdr()

    def is_live(session_id: str) -> bool:
        try:
            return herdr.is_running(session_id)
        except Exception:
            return True  # an hc outage must not let the 7-day prune drop entries

    return Router(herdr, lambda: Watchlist(is_live=is_live), cfg)


async def handle_message(event, client):
    channel = event.get("channel")
    why = reason(event, cfg["notify_user"], dm_channel)
    if why:
        log.info("dropped (%s) user=%s channel=%s", why, event.get("user", "unknown"), channel)
        return
    if not dedupe.first_time(f"{channel}:{event.get('ts')}"):
        log.info("dropped (duplicate) ts=%s", event.get("ts"))
        return
    file_paths, notes = [], []
    if event.get("files"):
        file_paths, notes = await _download_files(
            event["files"], event.get("thread_ts") or event["ts"])
    await _dispatch(event, client, file_paths, notes)


# -- Main ---------------------------------------------------------------------

async def main():
    global cfg, dm_channel, router
    setup_logging(ORBY_DIR / "orby.log")
    cfg = require_bot_config()
    app = AsyncApp(token=cfg["slack_bot_token"])
    app.event("message")(handle_message)
    try:
        cfg["workspace_url"] = workspace_url_from(await app.client.auth_test())
    except Exception as e:
        log.warning("auth.test failed (%s); !sessions will have no thread links", type(e).__name__)
    router = _build_router()

    resp = await app.client.conversations_open(users=cfg["notify_user"])
    dm_channel = resp["channel"]["id"]

    _cleanup_uploads(max_age_hours=24)  # clean stale uploads on startup
    handler = AsyncSocketModeHandler(app, cfg["slack_app_token"])
    log.info("Orby is online.")
    await handler.start_async()


if __name__ == "__main__":
    asyncio.run(main())
