"""Undo Slack's message-text escaping so the session receives what the owner typed."""
import re

_LINK = re.compile(r"<((?:https?|mailto):[^|>]*)(?:\|[^>]*)?>")


def decode(text: str) -> str:
    """`<url|label>` and `<url>` (http/https/mailto) -> url; user, channel and
    special mentions (`<@U…>`, `<#C…>`, `<!here>`) stay as they are; then unescape
    `&lt;` `&gt;` and, last, `&amp;`."""
    text = _LINK.sub(r"\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
