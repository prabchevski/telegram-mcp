"""Small, typed projections of cloud data. Never execute widget markup or mark items read."""
from __future__ import annotations

import base64
import json
import threading
from typing import Annotated, Literal

from pydantic import Field

from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import (ChatId, Id, Limit, Request, TopicId, HistoryMessage, cloud_chat,
                         message_record, text, topic, fingerprint)
from .tdjson import TdlibError, TdlibProtocolError

Cursor = Annotated[str | None, Field(max_length=1024)]


class Result(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)


class Page(Request):
    cursor: Cursor = None
    limit: Limit = 20


class Exact(Request):
    chat_id: ChatId
    message_id: Id


def exact(session, request):
    chat = cloud_chat(session, request.chat_id)
    if chat.get("id") != request.chat_id:
        raise TdlibProtocolError("Unexpected chat")
    target = {"chat_id": request.chat_id, "message_id": request.message_id}
    message = session.request({"@type": "getMessage", **target})
    if (message.get("@type") != "message" or message.get("chat_id") != request.chat_id
            or message.get("id") != request.message_id):
        raise TdlibProtocolError("Unexpected message")
    return chat, message, target


def readable_content(content):
    kind = content["@type"]
    if kind == "messagePoll":
        return (content.get("poll", {}).get("question") or {}).get("text") or "[Poll]"
    if kind == "messageWidget":
        return (content.get("caption") or {}).get("text") or "[HTML widget]"
    data = content.get("list") or {}
    return "\n".join([(data.get("title") or {}).get("text") or "[Checklist]"] +
                     [("[x] " if task.get("completion_date") else "[ ] ") + task["text"]["text"]
                      for task in data.get("tasks", [])])


def sender(value):
    return (value or {}).get("user_id") or (value or {}).get("chat_id")


def _encode(req, session, value):
    scope = fingerprint(dict(req.model_dump(), kind=type(req).__name__), session.user_id)
    return base64.urlsafe_b64encode(json.dumps([scope, value]).encode()).decode()


def _decode(req, session, default):
    if not req.cursor:
        return default
    try:
        _, value = json.loads(base64.b64decode(req.cursor, altchars=b"-_", validate=True))
        if _encode(req, session, value) == req.cursor and type(value) is type(default):
            return value
    except (ValueError, TypeError, RecursionError):
        pass
    raise ValueError("Invalid cursor or changed filters; start a new search")


class Engagement(Exact, Page):
    pass


class Viewer(OutputModel):
    user_id: Id
    view_date: int


class Reaction(OutputModel):
    kind: str
    emoji: UntrustedText | None = None
    custom_emoji_id: str | None = None
    total: int | None = None
    sender_id: int | None = None
    date: int | None = None


def _reaction(entry):
    value = entry["type"]
    return Reaction(kind=value["@type"], emoji=text(value["emoji"], 64) if value.get("emoji") else None,
                    custom_emoji_id=str(value["custom_emoji_id"]) if "custom_emoji_id" in value else None,
                    total=entry.get("total_count"), sender_id=sender(entry.get("sender_id")), date=entry.get("date"))


class EngagementResult(Result):
    chat_id: ChatId
    message_id: Id
    read_state: str = "unavailable"
    read_date: int | None = None
    viewers: list[Viewer] | None = None
    viewer_count: int | None = None
    view_count: int | None = None
    reaction_counts: list[Reaction]
    reactions: list[Reaction] | None = None
    next_cursor: Cursor = None


def engagement(session, req):
    offset = _decode(req, session, "")
    _, msg, target = exact(session, req)
    properties = session.request({"@type": "getMessageProperties", **target})
    info = msg.get("interaction_info") or {}
    reactions = info.get("reactions") or {}
    result = EngagementResult(**target, view_count=info.get("view_count"),
                              reaction_counts=[_reaction(r) for r in reactions.get("reactions", [])])
    if msg.get("is_outgoing") and properties.get("can_get_read_date"):
        date = session.request({"@type": "getMessageReadDate", **target})
        result.read_state, result.read_date = date["@type"], date.get("read_date")
    if msg.get("is_outgoing") and properties.get("can_get_viewers"):
        rows = session.request({"@type": "getMessageViewers", **target})["viewers"]
        result.viewer_count = len(rows)
        result.viewers = [Viewer(user_id=r["user_id"], view_date=r["view_date"]) for r in rows[:100]]
    if reactions.get("can_get_added_reactions"):
        page = session.request({"@type": "getMessageAddedReactions", **target, "reaction_type": None,
                                "offset": offset, "limit": req.limit})
        result.reactions = [_reaction(r) for r in page["reactions"][:req.limit]]
        if page.get("next_offset") and page["next_offset"] != offset:
            result.next_cursor = _encode(req, session, page["next_offset"])
    return result


class Counts(Request):
    chat_id: ChatId
    topic_id: TopicId | None = None
    local_only: bool = False


class CountsResult(Result):
    chat_id: ChatId
    topic_id: TopicId | None
    approximate: Literal[True] = True
    counts: dict[str, int | None]


def counts(session, req):
    cloud_chat(session, req.chat_id)
    kinds = ("Document", "Photo", "Video", "Audio", "VoiceNote", "VideoNote", "Url", "Poll", "Pinned")
    values = session.request({"@type": "getChatMessageCounts", "chat_id": req.chat_id,
                              "topic_id": topic(req.topic_id), "return_local": req.local_only,
                              "filters": [{"@type": "searchMessagesFilter" + k} for k in kinds]})["counts"]
    return CountsResult(chat_id=req.chat_id, topic_id=req.topic_id,
                        counts={k: v if v >= 0 else None for k, v in zip(kinds, values, strict=True)})


class Events(Page):
    chat_id: ChatId
    query: str = Field(default="", max_length=200)
    user_ids: list[Id] = Field(default_factory=list, max_length=20)


class Event(OutputModel):
    event_id: str
    date: int
    actor_id: int | None
    action: str
    affected_id: int | None
    message_id: int | None
    changes: dict[str, UntrustedText]


class EventPage(Result):
    items: list[Event]
    next_cursor: Cursor = None


def events(session, req):
    offset = _decode(req, session, 0)
    if not 0 <= offset < 2**63:
        raise ValueError("Invalid event cursor")
    if cloud_chat(session, req.chat_id)["type"]["@type"] != "chatTypeSupergroup":
        raise ValueError("Event logs require a supergroup or channel")
    rows = session.request({"@type": "getChatEventLog", "chat_id": req.chat_id, "query": req.query,
                            "from_event_id": str(offset), "limit": req.limit, "filters": None,
                            "user_ids": req.user_ids})["events"]
    result = EventPage(items=[])
    for row in rows:
        action = row["action"]
        msg = action.get("message") or action.get("new_message") or {}
        changes = {key: text(str(val), 256) for key, val in action.items()
                   if isinstance(val, bool) or key in {"old_title", "new_title", "old_description",
                                                      "new_description", "old_username", "new_username"}}
        result.items.append(Event(event_id=str(row["id"]), actor_id=sender(row.get("member_id")),
                                  action=action["@type"], date=row["date"], changes=changes,
                                  affected_id=sender(action.get("member_id")) or action.get("user_id"),
                                  message_id=msg.get("id") or action.get("message_id")))
    if rows and int(rows[-1]["id"]) != offset:
        result.next_cursor = _encode(req, session, int(rows[-1]["id"]))
    return result


class TopicRow(OutputModel):
    topic_id: ChatId
    source: str
    source_chat_id: ChatId | None
    title: UntrustedText | None = None
    pinned: bool
    last_message_id: int | None


class TopicPage(Result):
    items: list[TopicRow]
    next_cursor: Cursor = None
    coverage_limited: bool = False


class SavedTopics:
    """Observe updates from the beginning of each session, without storing messages."""
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}
        self.capped = False

    def observe(self, update):
        if update.get("@type") != "updateSavedMessagesTopic":
            return
        row = update["topic"]
        with self.lock:
            if not int(row["order"]):
                self.rows.pop(row["id"], None)
            elif len(self.rows) < 5000 or row["id"] in self.rows:
                self.rows[row["id"]] = (int(row["order"]), TopicRow(
                    topic_id=row["id"], source=row["type"]["@type"], source_chat_id=row["type"].get("chat_id"),
                    pinned=row["is_pinned"], last_message_id=(row.get("last_message") or {}).get("id")))
            else:
                self.capped = True

    def page(self, session, req):
        start = _decode(req, session, 0)
        if not 0 <= start < 5000:
            raise ValueError("Invalid topic cursor")
        complete = False
        for _ in range(5):
            with self.lock:
                if len(self.rows) > start + req.limit or self.capped:
                    break
            try:
                session.request({"@type": "loadSavedMessagesTopics", "limit": 50})
            except TdlibError as exc:
                if exc.code != 404:
                    raise
                complete = True
                break
        with self.lock:
            rows = sorted(self.rows.values(), key=lambda pair: (pair[0], pair[1].topic_id), reverse=True)
        items = [row.model_copy() for _, row in rows[start:start + req.limit]]
        for row in items:
            if row.source_chat_id is not None:
                try:
                    row.title = text(cloud_chat(session, row.source_chat_id).get("title", ""), 256)
                except (TdlibError, ValueError):
                    pass
        end = start + len(items)
        more = end < len(rows) or (not complete and not self.capped)
        return TopicPage(items=items, next_cursor=_encode(req, session, end) if items and more else None,
                         coverage_limited=self.capped or (not complete and not items))


class SavedHistory(Page):
    topic_id: ChatId


class Feed(Page):
    from_read_position: bool = False


class Messages(Result):
    items: list[HistoryMessage]
    next_cursor: Cursor = None
    unavailable: Literal["not_enabled", "premium_required"] | None = None


def saved_history(session, req):
    anchor = _decode(req, session, 0)
    if not 0 <= anchor < 2**53:
        raise ValueError("Invalid history cursor")
    rows = session.request({"@type": "getSavedMessagesTopicHistory", "saved_messages_topic_id": req.topic_id,
                            "from_message_id": anchor, "offset": 0, "limit": req.limit + 1})["messages"]
    items = []
    for row in rows:
        if row["chat_id"] != session.user_id:
            raise TdlibProtocolError("Unexpected Saved Messages chat")
        if row["id"] != anchor:
            items.append(message_record(row, {"title": "Saved Messages"}))
    result = Messages(items=items[:req.limit])
    if result.items:
        result.next_cursor = _encode(req, session, result.items[-1].message_id)
    return result


def option(session, name):
    return session.request({"@type": "getOption", "name": name}).get("value")


def newsfeed(session, req):
    position = _decode(req, session, [])
    if position and (len(position) != 3 or any(type(n) is not int for n in position)
                     or not 0 < position[0] < 2**31 or not -(2**53) < position[1] < 0
                     or not 0 < position[2] < 2**53):
        raise ValueError("Invalid newsfeed position")
    if option(session, "is_newsfeed_available") is not True:
        return Messages(items=[], unavailable="not_enabled")
    if option(session, "need_premium_for_newsfeed") and not session.request({"@type": "getMe"}).get("is_premium"):
        return Messages(items=[], unavailable="premium_required")
    start = dict(zip(("date", "chat_id", "message_id"), position)) if position else None
    rows = session.request({"@type": "getNewsfeed", "from_read_position": req.from_read_position and not start,
                            "from_position": {"@type": "newsfeedPosition", **start} if start else None,
                            "offset": 0, "limit": req.limit + 1})["messages"]
    result = Messages(items=[])
    chats = {}
    for row in rows:
        key = [row["date"], row["chat_id"], row["id"]]
        if key == position:
            continue
        if key[1] not in chats:
            chats[key[1]] = cloud_chat(session, key[1])
        if not chats[key[1]]["type"].get("is_channel"):
            raise TdlibProtocolError("Unexpected non-channel feed item")
        result.items.append(message_record(row, chats[key[1]]))
        result.next_cursor = _encode(req, session, key)
        if len(result.items) == req.limit:
            break
    return result
