"""Exact manual quotes for native Telegram replies."""
from __future__ import annotations

MAX_QUOTE_UNITS = 1024  # TDLib option message_reply_quote_length_max
# Telegram keeps only these formatting entities inside a quote.
_QUOTE_ENTITIES = frozenset({"textEntityTypeBold", "textEntityTypeItalic", "textEntityTypeUnderline",
    "textEntityTypeStrikethrough", "textEntityTypeSpoiler", "textEntityTypeCustomEmoji"})


def _units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def validate_quote(quote: str | None, message_id: int | None) -> None:
    if quote is None:
        return
    if not isinstance(quote, str) or not quote or quote != quote.strip():
        raise ValueError("reply_quote must be nonempty text without surrounding whitespace")
    try:
        size = _units(quote)
    except UnicodeEncodeError:
        raise ValueError("reply_quote must be valid Unicode text") from None
    if size > MAX_QUOTE_UNITS:
        raise ValueError("reply_quote is limited to 1024 UTF-16 units")
    if message_id is None:
        raise ValueError("reply_quote requires reply_to_message_id")


def native_quote(message: dict, quote: str) -> dict:
    """Locate one verbatim fragment in the current text or caption of the message."""
    content = message.get("content") or {}
    source = content.get("text") if content.get("@type") == "messageText" else content.get("caption")
    value = source.get("text") if isinstance(source, dict) else None
    index = value.find(quote) if isinstance(value, str) else -1
    if index < 0:
        raise ValueError("reply_quote is not a verbatim part of the message text or caption")
    if value.find(quote, index + 1) >= 0:
        raise ValueError("reply_quote occurs more than once in the message; use a longer fragment")
    start, length = _units(value[:index]), _units(quote)
    entities = []
    for entity in source.get("entities") or []:
        kind = entity.get("type") or {}
        first = max(entity["offset"], start)
        last = min(entity["offset"] + entity["length"], start + length)
        if kind.get("@type") in _QUOTE_ENTITIES and first < last:
            entities.append({"@type": "textEntity", "offset": first - start, "length": last - first, "type": kind})
    return {"@type": "inputTextQuote", "position": start,
            "text": {"@type": "formattedText", "text": quote, "entities": entities}}


def quoted_text(reply_to: dict | None) -> str | None:
    quote = (reply_to or {}).get("quote") or {}
    value = (quote.get("text") or {}).get("text")
    return value if isinstance(value, str) and value else None
