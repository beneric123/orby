"""Slack message formatting utilities.

Message splitting for Slack's character limits.
"""

SLACK_MSG_LIMIT = 3800  # Practical limit (hard limit is 40k, but >4k gets unreadable)


def split_message(text: str, limit: int = SLACK_MSG_LIMIT) -> list[str]:
    """Split text into chunks at natural boundaries for Slack."""
    if len(text) <= limit:
        return [text]

    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break
        # Prefer splitting at double-newline, then single-newline, then hard cut
        split_at = text.rfind("\n\n", 0, limit)
        if split_at == -1:
            split_at = text.rfind("\n", 0, limit)
        if split_at == -1:
            split_at = limit
        chunks.append(text[:split_at])
        text = text[split_at:].lstrip("\n")
    return chunks
