"""Configuration loader for Orby.

Reads ~/.orby/config.env and provides typed defaults.
Environment variables always take precedence over the file.
"""

import os
from pathlib import Path

ORBY_DIR = Path.home() / ".orby"


def _load_env_file():
    env_file = ORBY_DIR / "config.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_config() -> dict:
    """Load config.env key=value pairs and return a config dict."""
    _load_env_file()
    return {
        "slack_bot_token": os.environ["SLACK_BOT_TOKEN"],
        "slack_app_token": os.environ["SLACK_APP_TOKEN"],
        "default_cwd": os.environ.get("ORBY_DEFAULT_CWD", str(Path.home())),
        "max_working": int(os.environ.get("ORBY_MAX_WORKING", "4")),
        "max_open": int(os.environ.get("ORBY_MAX_OPEN", "15")),
        "herdr_space": os.environ.get("ORBY_HERDR_SPACE"),
        "herdr_workspace": os.environ.get("ORBY_HERDR_WORKSPACE", ""),
        "owner_name": os.environ.get("ORBY_OWNER_NAME") or "the owner",
        "notify_user": os.environ.get("ORBY_NOTIFY_USER"),
    }


def require_bot_config() -> dict:
    """load_config() for the bot: ORBY_NOTIFY_USER is mandatory (single-user gate)."""
    _load_env_file()
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "ORBY_NOTIFY_USER"):
        if not os.environ.get(name):
            raise RuntimeError(f"{name} is not set (env or {ORBY_DIR / 'config.env'})")
    return load_config()
