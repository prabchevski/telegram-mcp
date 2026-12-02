"""Delegate bounded reads and new native reply drafts to one Telegram profile."""
from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path

from .chat_drafts import SetDraftRequest, set_draft, version
from .dots_events import digest, NAMES
from .navigation import HistoryRequest, Navigation, cloud_chat, message_record
from .policy import Policy
from .workflows import BoundedSession

KINDS = {"text": "messageText", "voice": "messageVoiceNote"}


class Delegation:
    def __init__(self, backend, owner, chats, kinds, draft_dir: Path, *, stopping=None):
        self.backend = backend
        self.owner = owner
        self.chats = frozenset(chats)
        self.kinds = frozenset(kinds)
        self.draft_dir = draft_dir
        self.navigation = Navigation()
        self.stopping = stopping

    def scoped(self, chat, action, kind=None):
        if chat not in self.chats or (kind is not None and kind not in self.kinds):
            raise ValueError("Outside the local delegation policy")
        with self.backend._operation_lock:
            if self.stopping is not None and self.stopping.is_set():
                raise ValueError("Telegram service is stopping")
            policy = Policy.load(self.backend.profile)
            if policy.expected_user_id != self.owner:
                raise ValueError("Delegated account changed")
            session = self.backend._ready(policy)
            if (session.state or {}).get("@type") != "authorizationStateReady":
                raise ValueError("Telegram authorization is unavailable")
            bounded = BoundedSession(session)
            info = cloud_chat(bounded, chat)
            if info.get("id") != chat:
                raise ValueError("Telegram returned another chat")
            typ = info["type"]
            if typ["@type"] in ("chatTypeBasicGroup", "chatTypeSupergroup"):
                basic = typ["@type"] == "chatTypeBasicGroup"
                field = "basic_group_id" if basic else "supergroup_id"
                group = bounded.request({"@type": "getBasicGroup" if basic else "getSupergroup", field: typ[field]})
                member = group.get("status", {})
                if member.get("@type") not in {"chatMemberStatusMember", "chatMemberStatusAdministrator",
                                                "chatMemberStatusCreator", "chatMemberStatusRestricted"} or not member.get("is_member", True):
                    raise ValueError("Group membership is unavailable")
            result = action(bounded, info)
            self.backend._verify_profile(policy, session)
            return result

    async def authorize(self, chat, kind=None):
        await asyncio.to_thread(self.scoped, chat, lambda session, info: None, kind)

    async def history(self, request: HistoryRequest):
        return await asyncio.to_thread(self.scoped, request.chat_id,
                                      lambda session, info: self.navigation.messages(session, request))

    def message(self, session, chat, mid):
        msg = session.request({"@type": "getMessage", "chat_id": chat, "message_id": mid})
        if (msg.get("id") != mid or msg.get("chat_id") != chat or msg.get("is_outgoing") is not False
                or msg.get("content", {}).get("@type") not in self.kinds):
            raise ValueError("Original incoming message is unavailable or outside policy")
        return msg

    async def event_message(self, data):
        chat, mid = data["chat_id"], data["message_id"]
        return await asyncio.to_thread(self.scoped, chat, lambda session, info:
            message_record(self.message(session, chat, mid), info).model_dump(mode="json"), data["message_type"])

    async def draft(self, data, text):
        chat, mid = data["chat_id"], data["message_id"]
        def save(session, info):
            msg = self.message(session, chat, mid)
            topic = msg.get("topic_id") or {}
            if topic and topic.get("@type") != "messageTopicForum":
                raise ValueError("This Telegram topic type is unsupported")
            req = SetDraftRequest(chat_id=chat, topic_id=topic.get("forum_topic_id"), text=text,
                reply_to_message_id=mid, expected_version=version(None),
                operation_id=digest("dot-reply", self.owner, chat, mid)[:32])
            return set_draft(session, req, self.draft_dir)
        return await asyncio.to_thread(self.scoped, chat, save, data["message_type"])

    def listen(self, loop, events, edits):
        # The receiver thread must never make a synchronous TDLib request.
        def update(item):
            typ = item.get("@type")
            if typ == "updateMessageEdited":
                if item.get("chat_id") in self.chats and item.get("edit_date", 0) > 0:
                    loop.call_soon_threadsafe(edits.put_nowait, (item["chat_id"], item["message_id"], item["edit_date"]))
                return
            if typ != "updateNewMessage":
                return
            msg = item.get("message", {})
            chat, mid = msg.get("chat_id"), msg.get("id")
            kind = msg.get("content", {}).get("@type")
            if chat not in self.chats or kind not in self.kinds or msg.get("is_outgoing") is not False:
                return
            emit = partial(loop.call_soon_threadsafe, events.record)
            emit(NAMES[0], chat, mid, kind, msg["date"])
            if msg.get("contains_unread_mention"):
                emit(NAMES[2], chat, mid, kind, msg["date"])
            if kind == KINDS["voice"]:
                emit(NAMES[3], chat, mid, kind, msg["date"])

        with self.backend._operation_lock:
            session = self.backend._ready(Policy.load(self.backend.profile))
            if session.user_id != self.owner:
                raise ValueError("Account mismatch")
            session.client.add_update_handler(update)
            return session.client, update

    async def consume_edits(self, edits, events):
        while True:
            chat, mid, stamp = await edits.get()
            try:
                kind = await asyncio.to_thread(self.scoped, chat, lambda s, _: self.message(s, chat, mid)["content"]["@type"])
                events.record(NAMES[1], chat, mid, kind, stamp)
            except (ValueError, RuntimeError, TimeoutError):
                continue  # Deleted, inaccessible, or outside this delegation.
