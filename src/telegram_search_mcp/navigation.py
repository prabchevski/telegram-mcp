"""Bounded cloud-chat navigation. No viewMessages/read acknowledgements are sent."""
from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from .models import OutputModel, TrustBoundary, UntrustedText, MessageRecord
from .tdjson import TdlibError, TdlibProtocolError

def nonzero(value: int) -> int:
    if value == 0:
        raise ValueError("A nonzero chat or sender ID is required")
    return value


Id = Annotated[int, Field(strict=True, ge=1, lt=2**53)]
TopicId = Annotated[int, Field(strict=True, ge=1, lt=2**31)]
FolderId = Annotated[int, Field(strict=True, ge=2, lt=2**31)]
ChatId = Annotated[int, Field(strict=True, gt=-(2**53), lt=2**53), AfterValidator(nonzero)]
Limit = Annotated[int, Field(strict=True, ge=1, le=20)]
FILTERS = {"all": None, "document": "Document", "photo": "Photo", "video": "Video",
           "audio": "Audio", "voice": "VoiceAndVideoNote", "link": "Url", "mention": "UnreadMention", "pinned": "Pinned",
           "poll": "Poll", "all_mentions": "Mention", "unread_reaction": "UnreadReaction",
           "unread_poll_vote": "UnreadPollVote"}


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ChatListRequest(Request):
    query: str = Field(default="", max_length=200)
    chat_list: Literal["main", "archive", "folder"] = "main"
    folder_id: FolderId | None = None
    unread_only: bool = False
    cursor: str | None = Field(default=None, max_length=512)
    limit: Limit = 20

    @model_validator(mode="after")
    def folder_scope(self):
        if (self.chat_list == "folder") != (self.folder_id is not None):
            raise ValueError('folder_id is required exactly when chat_list="folder"')
        return self


def timestamp(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError()
        result = int(date.timestamp())
        if not 0 < result < 2**31:
            raise ValueError()
        return result
    except (ValueError, OverflowError):
        raise ValueError("Dates must be ISO 8601 with a timezone, for example 2026-09-16T10:00:00+01:00") from None


class HistoryRequest(Request):
    chat_id: ChatId
    date_from: str | None = Field(default=None, max_length=40)
    date_to: str | None = Field(default=None, max_length=40)
    unread_only: bool = False
    cursor: str | None = Field(default=None, max_length=512)
    limit: Limit = 20

    @model_validator(mode="after")
    def dates(self):
        low, high = timestamp(self.date_from), timestamp(self.date_to)
        if low is not None and high is not None and low >= high:
            raise ValueError("date_from must precede date_to (exclusive)")
        return self


class SearchRequest(HistoryRequest):
    query: str = Field(default="", max_length=200)
    sender_id: ChatId | None = None
    media_type: Literal["all", "document", "photo", "video", "audio", "voice", "link", "mention", "pinned", "poll", "all_mentions", "unread_reaction", "unread_poll_vote"] = "all"
    topic_id: TopicId | None = None


    @model_validator(mode="after")
    def check_filter(self):
        if self.media_type in {"mention", "unread_reaction", "unread_poll_vote"} and (
                self.query or self.sender_id is not None):
            raise ValueError("Unread event filters cannot be combined with text or sender")
        return self


class ThreadRequest(Request):
    chat_id: ChatId
    message_id: Id
    cursor: str | None = Field(default=None, max_length=512)
    limit: Limit = 20


class ScheduledRequest(Request):
    chat_id: ChatId
    cursor: str | None = Field(default=None, max_length=512)
    limit: Limit = 20


class ChatRecord(OutputModel):
    chat_id: int
    title: UntrustedText
    chat_type: str
    unread_count: int
    unread_mention_count: int
    is_marked_as_unread: bool
    last_read_inbox_message_id: int
    last_message_id: int | None


class ChatPage(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    items: list[ChatRecord] = Field(max_length=20)
    next_cursor: str | None
    scope: str
    coverage_limited: bool
    folder_id: FolderId | None = Field(default=None, exclude_if=lambda value: value is None)


class HistoryMessage(MessageRecord):
    is_outgoing: bool
    is_unread: bool
    reply_to_message_id: int | None = None
    topic_id: int | None = None
    file_name: UntrustedText | None = None
    file_size: int | None = None
    scheduled_at: int | None = None


class HistoryPage(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    items: list[HistoryMessage] = Field(max_length=20)
    next_cursor: str | None
    scanned_count: int


def text(value: str, maximum: int = 4000) -> UntrustedText:
    return UntrustedText(value=value[:maximum], truncated=len(value) > maximum, original_character_count=len(value))


def cloud_chat(session, chat_id: int) -> dict:
    chat = session.get_chat(chat_id)
    if chat.get("type", {}).get("@type") not in {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}:
        raise ValueError("Only accessible non-secret cloud chats are supported")
    return chat


def topic(value: int | None) -> dict | None:
    return {"@type": "messageTopicForum", "forum_topic_id": value} if value else None


def message_record(message: dict, chat: dict) -> HistoryMessage:
    content = message.get("content") or {}
    kind = content.get("@type", "messageUnsupported")
    formatted = content.get("text") if kind == "messageText" else content.get("caption")
    value = (formatted or {}).get("text", "")
    if kind in {"messagePoll", "messageChecklist", "messageWidget"}:
        from .insights import readable_content
        value = readable_content(content)
    file_name, file_size = None, None
    for key in ("document", "audio", "video", "voice_note", "video_note", "animation"):
        media = content.get(key)
        if isinstance(media, dict):
            if media.get("file_name"):
                file_name = text(str(media["file_name"]), 256)
            file = media.get(key.replace("_note", "")) or {}
            file_size = file.get("size") or file.get("expected_size") or None
            recognition = media.get("speech_recognition_result") or {}
            if not value and recognition.get("@type") == "speechRecognitionResultText":
                value = recognition.get("text", "")
    sender = message.get("sender_id") or {}
    reply = message.get("reply_to") or {}
    schedule = message.get("scheduling_state") or {}
    outgoing = bool(message.get("is_outgoing"))
    topic_info = message.get("topic_id") or {}
    return HistoryMessage(chat_id=int(message["chat_id"]), chat_title=text(str(chat.get("title", "")), 256),
        message_id=int(message["id"]), sender_id=sender.get("user_id") or sender.get("chat_id"),
        sent_at=datetime.fromtimestamp(message.get("date", 0), timezone.utc), text=text(str(value)), content_type=kind[:80],
        is_outgoing=outgoing, is_unread=not outgoing and message["id"] > chat.get("last_read_inbox_message_id", 0),
        reply_to_message_id=reply.get("message_id"), topic_id=topic_info.get("forum_topic_id"),
        file_name=file_name, file_size=file_size, scheduled_at=schedule.get("send_date"))


def fingerprint(params: dict, user_id: int) -> str:
    value = {k: v for k, v in params.items() if k not in {"cursor", "limit"}}
    # Bind to effective date bounds, not spelling (Z and +00:00 are identical).
    for key in ("date_from", "date_to"):
        if key in value:
            value[key] = timestamp(value[key])
    return hashlib.sha256(json.dumps([user_id, value], sort_keys=True).encode()).hexdigest()[:24]


def cursor_at(position: int, fingerprint: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([position, fingerprint]).encode()).decode()


def cursor_position(cursor: str | None, fingerprint: str) -> int:
    if cursor is None:
        return 0
    try:
        value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError()
        position, digest = value
        if type(position) is not int or not 0 < position < 2**53 or digest != fingerprint:
            raise ValueError()
        return position
    except (ValueError, TypeError, UnicodeError):
        from .tdlib_backend import CursorError
        raise CursorError("Invalid cursor or changed filters; start a new search") from None


def _folder_chat_ids(session, folder_id: int, query: str, deadline: float) -> tuple[list[int], bool]:
    chat_list = {"@type": "chatListFolder", "chat_folder_id": folder_id}
    ids = []
    exhausted = False
    for _ in range(5):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            session.request({"@type": "loadChats", "chat_list": chat_list, "limit": 100},
                            timeout=min(remaining, 8))
        except TdlibError as exc:
            if exc.code == 400 and exc.message == "Chat list not found":
                raise ValueError("The selected Telegram chat folder is unavailable") from None
            if exc.code != 404:
                raise
            exhausted = True

        # loadChats yields updates, never IDs. An OK may load fewer than requested;
        # an empty initial getChats can also be just an unopened folder.
        response = session.request({"@type": "getChats", "chat_list": chat_list, "limit": 501},
                                   timeout=max(1, min(8, deadline - time.monotonic())))
        ids = list(dict.fromkeys(response["chat_ids"]))
        if exhausted or len(ids) > 500:
            break

    limited = not exhausted or len(ids) > 500
    ids = ids[:500]
    if query and ids:
        # Keep native folder order and scope even for @username queries.
        response = session.request({"@type": "searchChats", "query": query, "type_filter": None, "limit": 500},
                                   timeout=max(1, min(8, deadline - time.monotonic())))
        matches = set(response["chat_ids"])
        limited |= response.get("total_count", len(matches)) > len(matches)
        ids = [chat_id for chat_id in ids if chat_id in matches]
    return ids, limited


def _folder_username_matches(session, chat: dict, username: str, timeout: float) -> bool:
    chat_type = chat["type"]
    if chat_type["@type"] == "chatTypePrivate":
        request = {"@type": "getUser", "user_id": chat_type["user_id"]}
    elif chat_type["@type"] == "chatTypeSupergroup":
        request = {"@type": "getSupergroup", "supergroup_id": chat_type["supergroup_id"]}
    else:
        return False
    profile = session.request(request, timeout=timeout)
    active_usernames = (profile.get("usernames") or {}).get("active_usernames", [])
    return any(active.casefold() == username for active in active_usernames)


class Navigation:
    def __init__(self):
        self.snapshots: dict[str, tuple] = {}

    def list_chats(self, session, request: ChatListRequest) -> dict:
        params = request.model_dump()
        if request.folder_id is None:
            params.pop("folder_id")
        digest = fingerprint(params, session.user_id)
        now = time.monotonic()
        deadline = now + 40
        query = request.query.strip()
        folder_username = query[1:].casefold() if request.folder_id is not None and query.startswith("@") else None
        self.snapshots = {k: v for k, v in self.snapshots.items() if v[0] > now}
        if request.cursor:
            try:
                token, offset = request.cursor.split(":")
                expires, expected, ids, limited = self.snapshots[token]
                offset = int(offset)
                if expected != digest or not 0 <= offset <= len(ids):
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                from .tdlib_backend import CursorError
                raise CursorError("Chat cursor expired or filters changed; start a new listing") from None
        else:
            if request.folder_id is not None:
                ids, limited = _folder_chat_ids(session, request.folder_id, query.removeprefix("@"), deadline)
            elif query.startswith("@"):
                chat = session.request({"@type": "searchPublicChat", "username": query[1:]})
                ids = [chat["id"]]
                limited = False
            else:
                payload = ({"@type": "searchChats", "query": query, "type_filter": None, "limit": 500} if query else
                           {"@type": "getChats", "chat_list": {"@type": "chatListArchive" if request.chat_list == "archive" else "chatListMain"}, "limit": 500})
                ids = list(dict.fromkeys(session.request(payload).get("chat_ids", [])))[:500]
                limited = len(ids) >= 500
            token, offset = uuid.uuid4().hex, 0
            if len(self.snapshots) >= 16:
                self.snapshots.pop(next(iter(self.snapshots)))
            self.snapshots[token] = (now + 600, digest, ids, limited)
        items, scanned = [], 0
        while offset < len(ids) and len(items) < request.limit and scanned < 60 and time.monotonic() < deadline:
            chat_id = ids[offset]
            chat = session.get_chat(chat_id, timeout=max(1, min(5, deadline - time.monotonic())))
            offset += 1
            scanned += 1
            if request.folder_id is not None and chat.get("id") != chat_id:
                raise TdlibProtocolError("TDLib returned a chat outside the selected folder snapshot")
            if chat.get("type", {}).get("@type") == "chatTypeSecret":
                continue
            if request.unread_only and not (chat.get("unread_count") or chat.get("is_marked_as_unread") or chat.get("unread_mention_count")):
                continue
            if folder_username is not None and not _folder_username_matches(
                session, chat, folder_username, timeout=max(1, min(5, deadline - time.monotonic())),
            ):
                continue
            items.append(ChatRecord(chat_id=chat["id"], title=text(str(chat.get("title", "")), 256),
                chat_type=chat.get("type", {}).get("@type", "unknown"), unread_count=chat.get("unread_count", 0),
                unread_mention_count=chat.get("unread_mention_count", 0), is_marked_as_unread=bool(chat.get("is_marked_as_unread")),
                last_read_inbox_message_id=chat.get("last_read_inbox_message_id", 0), last_message_id=(chat.get("last_message") or {}).get("id")))
        scope = "known_chats" if request.query and request.folder_id is None else request.chat_list
        return ChatPage(items=items, next_cursor=f"{token}:{offset}" if offset < len(ids) else None,
                        scope=scope, folder_id=request.folder_id, coverage_limited=limited).model_dump(mode="json")

    def messages(self, session, request: HistoryRequest | SearchRequest | ThreadRequest | ScheduledRequest) -> dict:
        chat = cloud_chat(session, request.chat_id)
        digest = fingerprint({**request.model_dump(), "kind": type(request).__name__}, session.user_id)
        before = cursor_position(request.cursor, digest)
        low = timestamp(getattr(request, "date_from", None))
        high = timestamp(getattr(request, "date_to", None))
        unread = getattr(request, "unread_only", False)
        read_id = chat.get("last_read_inbox_message_id", 0)
        start_id = before
        include_start = False
        if not before and high:
            try:
                anchor = session.request({"@type": "getChatMessageByDate", "chat_id": request.chat_id, "date": high - 1})
                start_id = int(anchor["id"])
                include_start = True
            except TdlibError as exc:
                if exc.code == 404:
                    return HistoryPage(items=[], next_cursor=None, scanned_count=0).model_dump(mode="json")
                raise
        items, scanned, seen = [], 0, set()
        next_id = None
        deadline = time.monotonic() + 45
        for _ in range(5):
            if time.monotonic() >= deadline:
                break
            # Message IDs are structured TDLib identifiers, not integer offsets.
            # In the pinned runtime offset=0 excludes an exact anchor; -1 keeps
            # the first date-bound anchor (OrderedMessages::get_history).
            payload = {"chat_id": request.chat_id, "from_message_id": start_id,
                       "offset": -1 if include_start else 0, "limit": 50}
            if isinstance(request, ScheduledRequest):
                payload = {"@type": "getChatScheduledMessages", "chat_id": request.chat_id}
            elif isinstance(request, ThreadRequest):
                payload.update({"@type": "getMessageThreadHistory", "message_id": request.message_id})
            elif isinstance(request, SearchRequest):
                sender = None if request.sender_id is None else ({"@type": "messageSenderUser", "user_id": request.sender_id} if request.sender_id > 0 else {"@type": "messageSenderChat", "chat_id": request.sender_id})
                filter_name = FILTERS[request.media_type]
                payload.update({"@type": "searchChatMessages", "query": request.query, "sender_id": sender,
                    "topic_id": topic(request.topic_id), "filter": {"@type": "searchMessagesFilter" + filter_name} if filter_name else None})
            else:
                payload.update({"@type": "getChatHistory", "only_local": False})
            response = session.request(payload, timeout=max(1, min(15, deadline - time.monotonic())))
            rows = sorted((m for m in response.get("messages", []) if m is not None),
                          key=lambda m: m["id"], reverse=True)
            search_next = response.get("next_from_message_id") if isinstance(request, SearchRequest) else None
            if search_next is not None:
                if type(search_next) is not int or not 0 <= search_next < 2**53:
                    raise TdlibProtocolError("Invalid chat-search continuation returned by TDLib")
                # A date anchor that doesn't match the query can make offset=-1
                # return one newer match. It is filtered below; its continuation
                # is still valid when the next request switches to offset=0.
                if search_next and start_id and not include_start and search_next >= start_id:
                    raise TdlibProtocolError("Chat-search continuation did not advance")
                if search_next and rows and search_next > min(row["id"] for row in rows):
                    raise TdlibProtocolError("Chat-search continuation overlaps returned messages")
            progressed, finished = False, False
            for index, message in enumerate(rows):
                mid = message["id"]
                if mid in seen or (start_id and (mid > start_id or (mid == start_id and not include_start))):
                    continue
                seen.add(mid)
                # A channel post's discussion can live in its linked group.
                if not isinstance(request, ThreadRequest) and message.get("chat_id") != request.chat_id:
                    continue
                progressed = True
                scanned += 1
                next_id = mid
                if low and message.get("date", 0) < low or unread and mid <= read_id:
                    finished = True
                    break
                if high and message.get("date", 0) >= high or unread and message.get("is_outgoing"):
                    continue
                actual_chat = chat if message["chat_id"] == chat["id"] else cloud_chat(session, message["chat_id"])
                items.append(message_record(message, actual_chat))
                if len(items) == request.limit:
                    # A partially consumed TDLib page resumes at the last item.
                    # Once all rows are consumed, honor the server's continuation,
                    # including its explicit end marker.
                    next_id = search_next if index == len(rows) - 1 and search_next is not None else mid
                    return HistoryPage(items=items, next_cursor=cursor_at(next_id, digest) if next_id else None,
                                       scanned_count=scanned).model_dump(mode="json")
            if finished or isinstance(request, ScheduledRequest):
                next_id = None
                break
            if search_next is not None:
                # Empty and short search pages can still have a continuation.
                # Pass the opaque TDLib ID through unchanged, never subtract one.
                next_id = search_next or None
                if next_id is None:
                    break
            elif not progressed:
                next_id = None
                break
            start_id = next_id
            include_start = False
        return HistoryPage(items=items, next_cursor=cursor_at(next_id, digest) if next_id else None, scanned_count=scanned).model_dump(mode="json")


REQUESTS = {"list_chats": ChatListRequest, "get_chat_history": HistoryRequest,
            "search_chat_messages": SearchRequest, "get_message_thread": ThreadRequest,
            "get_scheduled_messages": ScheduledRequest}
RESULTS = {name: ChatPage if name == "list_chats" else HistoryPage for name in REQUESTS}
