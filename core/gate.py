"""Single-user gate and event dedupe for the Orby bot."""

from collections import OrderedDict


def reason(event: dict, notify_user: str, dm_channel: str) -> str | None:
    """Why an event must be dropped, or None for a human message from the owner in the
    owner's DM with the bot. Messages an app or API client posted as the owner (they
    carry `app_id`, e.g. a Slack connector) are not the owner typing, so they never
    start or steer sessions."""
    if not (notify_user and dm_channel and event.get("user") == notify_user
            and event.get("channel") == dm_channel):
        return "not owner/DM"
    if event.get("app_id"):
        return "app-posted"
    if event.get("bot_id") or event.get("subtype") not in (None, "file_share"):
        return "not owner/DM"
    return None


def allowed(event: dict, notify_user: str, dm_channel: str) -> bool:
    return reason(event, notify_user, dm_channel) is None


class Dedupe:
    """Remembers the last `maxlen` keys; Slack may redeliver the same event."""

    def __init__(self, maxlen: int = 500):
        self._maxlen = maxlen
        self._seen: OrderedDict[str, None] = OrderedDict()

    def first_time(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen[key] = None
        if len(self._seen) > self._maxlen:
            self._seen.popitem(last=False)
        return True
