"""Read-only navigation using the pinned TDLib message, folder and forum APIs."""
from __future__ import annotations

import base64
import json
import re
from typing import Literal
from urllib.parse import SplitResult, parse_qsl, unquote, urlsplit

from pydantic import Field

from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import (
    ChatId, FolderId, HistoryMessage, Id, Limit, Request, TopicId, cloud_chat, fingerprint,
    message_record, text,
)
from .tdjson import TdlibError, TdlibProtocolError

_TELEGRAM_HOSTS = {"t.me", "telegram.me", "telegram.dog"}
_USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
_LINK_REQUIRED = "Use an exact Telegram message link (a public, private, or comment link)"
_LINK_UNAVAILABLE = (
    "The linked Telegram message is unavailable to this account. "
    "It may be deleted, inaccessible, or a link that opens only a forum topic."
)


class ResolveMessageLinkRequest(Request):
    url: str = Field(min_length=1, max_length=2048)


class GetMessageLinkRequest(Request):
    chat_id: ChatId
    message_id: Id
    for_album: bool = False
    in_message_thread: bool = False


class ListChatFoldersRequest(Request):
    pass


class ListForumTopicsRequest(Request):
    state: Literal["all", "open", "closed"] = "all"
    icon_custom_emoji_id: str | None = Field(default=None, pattern=r"^-?[1-9][0-9]{0,18}$")
    chat_id: ChatId
    query: str = Field(default="", max_length=200)
    unread_only: bool = Field(default=False, description="Include topics with unread messages, mentions, reactions or poll votes.")
    cursor: str | None = Field(default=None, max_length=512)
    limit: Limit = 20


class ResolveMessageLinkResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: ChatId
    message_id: Id
    topic_id: TopicId | None
    message_thread_id: Id | None
    is_public: bool
    for_album: bool
    media_timestamp: int
    checklist_task_id: int
    poll_option_id: str
    message: HistoryMessage


class GetMessageLinkResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: ChatId
    message_id: Id
    link: str
    is_public: bool


class ChatFolderRecord(OutputModel):
    folder_id: FolderId
    name: UntrustedText
    icon_name: UntrustedText
    color_id: int
    is_shareable: bool
    has_my_invite_links: bool


class ListChatFoldersResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    items: list[ChatFolderRecord]
    scope: Literal["account"] = "account"
    main_chat_list_position: int | None
    are_tags_enabled: bool | None


class ForumTopicRecord(OutputModel):
    chat_id: ChatId
    topic_id: TopicId
    name: UntrustedText
    creation_date: int
    is_general: bool
    is_closed: bool
    is_hidden: bool
    is_pinned: bool
    unread_count: int
    unread_mention_count: int
    unread_reaction_count: int
    unread_poll_vote_count: int
    last_message_id: int | None
    last_read_inbox_message_id: int


class ListForumTopicsResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: ChatId
    items: list[ForumTopicRecord] = Field(max_length=20)
    next_cursor: str | None
    total_count: int = Field(description="Approximate native count before the unread filter.")
    scanned_count: int


def _positive_number(value: str, maximum: int) -> bool:
    return bool(re.fullmatch(r"[0-9]{1,16}", value)) and 0 < int(value) <= maximum


def _parse_link(url: str) -> tuple[SplitResult, dict[str, str]]:
    """Check the input envelope before TDLib classifies and canonicalizes it."""
    if not url or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError(_LINK_REQUIRED)
    if not url.lower().startswith(("https://", "http://", "tg:")):
        url = "https://" + url
    elif url.lower().startswith("tg:") and not url.lower().startswith("tg://"):
        url = "tg://" + url[3:]
    try:
        parts = urlsplit(url)
        default_port = {"http": 80, "https": 443}.get(parts.scheme)
        if parts.username is not None or parts.password is not None or parts.port not in (None, default_port):
            raise ValueError()
        pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=50)
    except ValueError:
        raise ValueError(_LINK_REQUIRED) from None
    args = dict(pairs)
    if len(args) != len(pairs):
        raise ValueError(_LINK_REQUIRED)

    host = parts.hostname or ""
    if parts.scheme in {"http", "https"}:
        path = [unquote(segment) for segment in parts.path.removeprefix("/").removesuffix("/").split("/")]
        if host.removeprefix("www.") in _TELEGRAM_HOSTS:
            if path[0] == "s":
                path = path[1:]
        elif host.endswith(".t.me") and _USERNAME.fullmatch(host[:-5]):
            path.insert(0, host[:-5])
        else:
            raise ValueError(_LINK_REQUIRED)
        if path and path[0] == "c":
            valid = len(path) in (3, 4) and _positive_number(path[1], 2**53 - 1)
            ids = path[2:]
        else:
            valid = len(path) in (2, 3) and bool(_USERNAME.fullmatch(path[0]))
            ids = path[1:]
        if not valid or not all(_positive_number(value, 2**31 - 1) for value in ids):
            raise ValueError(_LINK_REQUIRED)
        if len(ids) == 2 and "thread" in args:
            raise ValueError(_LINK_REQUIRED)
    elif parts.scheme == "tg" and parts.path in ("", "/"):
        if host == "resolve":
            valid = _USERNAME.fullmatch(args.get("domain", "")) and "channel" not in args
        elif host == "privatepost":
            valid = _positive_number(args.get("channel", ""), 2**53 - 1) and "domain" not in args
        else:
            valid = False
        if not valid or not _positive_number(args.get("post", ""), 2**31 - 1):
            raise ValueError(_LINK_REQUIRED)
    else:
        raise ValueError(_LINK_REQUIRED)

    if any(key in args and not _positive_number(args[key], 2**31 - 1)
           for key in ("comment", "thread", "task")):
        raise ValueError(_LINK_REQUIRED)
    return parts, args


def _cloud_chat(session, chat_id: int, unavailable: str) -> dict:
    try:
        chat = cloud_chat(session, chat_id)
    except ValueError:
        raise ValueError(unavailable) from None
    except TdlibError as exc:
        if exc.code in (400, 403, 404):
            raise ValueError(unavailable) from None
        raise
    if chat.get("id") != chat_id:
        raise TdlibProtocolError("TDLib returned a different chat")
    return chat


def _exact_message(session, chat_id: int, message_id: int, unavailable: str) -> dict:
    try:
        message = session.request({"@type": "getMessage", "chat_id": chat_id, "message_id": message_id})
    except TdlibError as exc:
        if exc.code in (400, 403, 404):
            raise ValueError(unavailable) from None
        raise
    if message.get("chat_id") != chat_id or message.get("id") != message_id:
        raise ValueError(unavailable)
    return message


def _link_info(session, url: str) -> dict:
    try:
        return session.request({"@type": "getMessageLinkInfo", "url": url})
    except TdlibError as exc:
        if exc.code == 400:
            raise ValueError(_LINK_REQUIRED) from None
        if exc.code in (403, 404):
            raise ValueError(_LINK_UNAVAILABLE) from None
        raise


def resolve_message_link(session, request: ResolveMessageLinkRequest) -> dict:
    parts, args = _parse_link(request.url.strip())
    try:
        internal = session.request({"@type": "getInternalLinkType", "link": parts.geturl()})
    except TdlibError as exc:
        if exc.code in (400, 404):
            raise ValueError(_LINK_REQUIRED) from None
        raise
    if internal.get("@type") != "internalLinkTypeMessage":
        raise ValueError(_LINK_REQUIRED)
    url = internal["url"]
    info = _link_info(session, url)
    linked = info.get("message") or {}
    chat_id, message_id = info.get("chat_id"), linked.get("id")
    if (type(chat_id) is not int or not 0 < abs(chat_id) < 2**53
            or type(message_id) is not int or not 0 < message_id < 2**53
            or linked.get("chat_id") != chat_id):
        raise ValueError(_LINK_UNAVAILABLE)

    if "comment" in args:
        # The pinned runtime can return the parent post if the discussion
        # could not be resolved. A real linked comment lives in a different chat.
        canonical, canonical_args = _parse_link(url)
        if "comment" not in canonical_args:
            raise ValueError(_LINK_UNAVAILABLE)
        parent_query = "&".join(pair for pair in canonical.query.split("&")
                                if pair.partition("=")[0] != "comment")
        parent = _link_info(session, canonical._replace(query=parent_query).geturl())
        if not parent.get("chat_id") or parent["chat_id"] == chat_id:
            raise ValueError(_LINK_UNAVAILABLE)

    chat = _cloud_chat(session, chat_id, _LINK_UNAVAILABLE)
    message = _exact_message(session, chat_id, message_id, _LINK_UNAVAILABLE)
    topic = info.get("topic_id") or {}
    return ResolveMessageLinkResult(
        chat_id=chat_id, message_id=message_id, message=message_record(message, chat),
        topic_id=topic.get("forum_topic_id"), message_thread_id=topic.get("message_thread_id"),
        is_public=info["is_public"], for_album=info.get("for_album", False),
        media_timestamp=info.get("media_timestamp", 0), checklist_task_id=info.get("checklist_task_id", 0),
        poll_option_id=info.get("poll_option_id", ""),
    ).model_dump(mode="json")


def get_message_link(session, request: GetMessageLinkRequest) -> dict:
    unavailable = "The exact Telegram message is unavailable to this account"
    _cloud_chat(session, request.chat_id, unavailable)
    message = _exact_message(session, request.chat_id, request.message_id, unavailable)
    if (message.get("content") or {}).get("@type") == "messageForumTopicCreated":
        raise ValueError("This Telegram message opens a forum topic only")
    try:
        result = session.request({
            "@type": "getMessageLink", "chat_id": request.chat_id, "message_id": request.message_id,
            "media_timestamp": 0, "checklist_task_id": 0, "poll_option_id": "",
            "for_album": request.for_album, "in_message_thread": request.in_message_thread,
        })
    except TdlibError as exc:
        if exc.code in (400, 403, 404):
            raise ValueError("Telegram cannot generate a link for the exact message in this chat") from None
        raise
    try:
        parts, _ = _parse_link(result["link"])
        if parts.scheme != "https" or not result["link"].lower().startswith("https://"):
            raise ValueError()
    except (KeyError, TypeError, ValueError):
        raise TdlibProtocolError("TDLib returned an invalid Telegram HTTPS message link") from None
    return GetMessageLinkResult(
        chat_id=request.chat_id, message_id=request.message_id,
        link=result["link"], is_public=result["is_public"],
    ).model_dump(mode="json")


def list_chat_folders(session, request: ListChatFoldersRequest) -> dict:
    # The pinned API publishes the folder index as updateChatFolders; the
    # state snapshot gives access without consuming the shared update stream.
    state = session.request({"@type": "getCurrentState"})
    folders = next((update for update in state["updates"] if update.get("@type") == "updateChatFolders"), None)
    if folders is None:
        return ListChatFoldersResult(
            items=[], main_chat_list_position=None, are_tags_enabled=None,
        ).model_dump(mode="json")
    items = [
        ChatFolderRecord(
            folder_id=folder["id"], name=text(folder["name"]["text"]["text"], 256),
            icon_name=text(folder["icon"]["name"], 80), color_id=folder["color_id"],
            is_shareable=folder["is_shareable"], has_my_invite_links=folder["has_my_invite_links"],
        )
        for folder in folders["chat_folders"]
    ]
    return ListChatFoldersResult(
        items=items, main_chat_list_position=folders["main_chat_list_position"],
        are_tags_enabled=folders["are_tags_enabled"],
    ).model_dump(mode="json")


_ForumOffset = tuple[int, int, int]
_FORUM_START = (0, 0, 0)
_OFFSET_NAMES = ("offset_date", "offset_message_id", "offset_forum_topic_id")


def _valid_offset(value) -> bool:
    return (len(value) == 3
            and all(type(part) is int and 0 <= part < upper
                    for part, upper in zip(value, (2**31, 2**53, 2**31)))
            and (value[2] > 0 or not any(value)))


def _forum_cursor(cursor: str | None, digest: str) -> _ForumOffset:
    if cursor is None:
        return _FORUM_START
    try:
        bound, offset = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if bound == digest and isinstance(offset, list) and _valid_offset(offset) and any(offset):
            return tuple(offset)
    except (ValueError, TypeError):
        pass
    from .tdlib_backend import CursorError

    raise CursorError("Invalid forum cursor or changed filters; start a new topic listing")


def _forum_topic(row: dict, chat_id: int) -> ForumTopicRecord:
    info = row["info"]
    topic_id = info["forum_topic_id"]
    if info["chat_id"] != chat_id or type(topic_id) is not int or not 0 < topic_id < 2**31:
        raise TdlibProtocolError("TDLib returned an invalid topic target")
    return ForumTopicRecord(
        chat_id=chat_id, topic_id=topic_id, name=text(info["name"], 256),
        creation_date=info["creation_date"], is_general=info["is_general"],
        is_closed=info["is_closed"], is_hidden=info["is_hidden"], is_pinned=row["is_pinned"],
        unread_count=row["unread_count"], unread_mention_count=row["unread_mention_count"],
        unread_reaction_count=row["unread_reaction_count"], unread_poll_vote_count=row["unread_poll_vote_count"],
        last_message_id=(row.get("last_message") or {}).get("id"),
        last_read_inbox_message_id=row["last_read_inbox_message_id"],
    )


def list_forum_topics(session, request: ListForumTopicsRequest) -> dict:
    params = request.model_dump()
    params.update(query=request.query.strip(), kind="list_forum_topics")
    digest = fingerprint(params, session.user_id)
    offset = _forum_cursor(request.cursor, digest)
    unavailable = "Telegram forum topics are unavailable in this chat"
    chat = _cloud_chat(session, request.chat_id, unavailable)
    extra = {}
    if request.state != "all" or request.icon_custom_emoji_id:
        if chat["type"]["@type"] != "chatTypeSupergroup":
            raise ValueError("Topic state and icon filters require a forum group")
        if not -(2**63) <= int(request.icon_custom_emoji_id or 0) < 2**63:
            raise ValueError("Invalid custom emoji ID")
        extra = dict(exclude_open=request.state == "closed", exclude_closed=request.state == "open",
                     icon_custom_emoji_id=request.icon_custom_emoji_id or "0")
    items, seen_ids, seen_offsets = [], set(), {offset}
    scanned, total = 0, None
    for _ in range(5):
        limit = request.limit - len(items)
        try:
            page = session.request({
                "@type": "getForumTopics", "chat_id": request.chat_id, "query": params["query"],
                **dict(zip(_OFFSET_NAMES, offset)), "limit": limit, **extra,
            })
        except TdlibError as exc:
            if exc.code in (400, 403, 404):
                raise ValueError(unavailable) from None
            raise
        if total is None:
            total = page["total_count"]
        rows = page["topics"]
        if len(rows) > limit:
            raise TdlibProtocolError("TDLib returned more forum topics than requested")
        scanned += len(rows)
        for row in rows:
            record = _forum_topic(row, request.chat_id)
            if record.topic_id in seen_ids:
                continue
            seen_ids.add(record.topic_id)
            if not request.unread_only or any((record.unread_count, record.unread_mention_count,
                                               record.unread_reaction_count, record.unread_poll_vote_count)):
                items.append(record)

        offset = tuple(page["next_" + name] for name in _OFFSET_NAMES)
        if not _valid_offset(offset):
            raise TdlibProtocolError("Invalid forum continuation returned by TDLib")
        if offset == _FORUM_START:
            break
        if offset in seen_offsets:
            raise TdlibProtocolError("TDLib forum continuation did not advance")
        seen_offsets.add(offset)
        if len(items) == request.limit:
            break

    cursor = None
    if offset != _FORUM_START:
        cursor = base64.urlsafe_b64encode(json.dumps([digest, offset], separators=(",", ":")).encode()).decode()
    return ListForumTopicsResult(
        chat_id=request.chat_id, items=items, next_cursor=cursor, total_count=total or 0, scanned_count=scanned,
    ).model_dump(mode="json")


NAVIGATION_REQUESTS = {
    "resolve_message_link": ResolveMessageLinkRequest,
    "get_message_link": GetMessageLinkRequest,
    "list_chat_folders": ListChatFoldersRequest,
    "list_forum_topics": ListForumTopicsRequest,
}
NAVIGATION_RESULTS = {
    "resolve_message_link": ResolveMessageLinkResult,
    "get_message_link": GetMessageLinkResult,
    "list_chat_folders": ListChatFoldersResult,
    "list_forum_topics": ListForumTopicsResult,
}
NAVIGATION_HANDLERS = {
    "resolve_message_link": resolve_message_link,
    "get_message_link": get_message_link,
    "list_chat_folders": list_chat_folders,
    "list_forum_topics": list_forum_topics,
}
