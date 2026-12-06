from __future__ import annotations

from contextlib import closing, contextmanager
import os
import queue
import sqlite3
import threading
import time

import pytest
from pydantic import ValidationError

from telegram_search_mcp import chat_changes
from telegram_search_mcp.chat_changes import ChatChanges, ChatChangesRequest
from telegram_search_mcp.platform_support import ensure_private_dir
from telegram_search_mcp.tdjson import TdClient
from telegram_search_mcp.tdlib_backend import CursorError


CHAT = -1000100
OTHER_CHAT = -1000200


class Transport:
    client_id = 1

    def __init__(self):
        self.incoming = queue.Queue()
        self.calls = []
        self.messages = {}

    def send(self, payload):
        self.calls.append(payload)
        chat_id = payload["chat_id"]
        if payload["@type"] == "getChat":
            response = {"@type": "chat", "id": chat_id, "type": {
                "@type": "chatTypeSecret" if chat_id == -99 else "chatTypeSupergroup",
            }}
        elif payload["@type"] == "getMessageLocally":
            assert not threading.current_thread().name.startswith("tdlib-receiver")
            response = self.messages.get((chat_id, payload["message_id"]), {
                "@type": "error", "code": 404, "message": "Not stored locally",
            })
        else:
            raise AssertionError(f"Unexpected native request: {payload['@type']}")
        self.incoming.put({**response, "@extra": payload["@extra"]})

    def receive(self, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except queue.Empty:
            return None


class Session:
    def __init__(self, user_id):
        self.user_id = user_id
        self.transport = Transport()
        self.client = TdClient(self.transport, receive_timeout=0.01)

    def get_chat(self, chat_id):
        return self.client.request({"@type": "getChat", "chat_id": chat_id}, timeout=2)

    def emit(self, *updates):
        # A barrier queued after the updates proves their callbacks have finished.
        for update in updates:
            self.transport.incoming.put(update)
        self.get_chat(CHAT)


@pytest.fixture
def directory(tmp_path):
    profile = tmp_path.resolve() / "profile"
    ensure_private_dir(profile)
    return profile / "chat-changes"


@contextmanager
def observing(directory, user_id=7):
    session = Session(user_id)
    observer = ChatChanges(directory, user_id)
    session.client.start()
    try:
        observer.attach(session.client)
        yield observer, session
    finally:
        try:
            observer.close()
        finally:
            session.client.stop()


def poll(observer, session, cursor=None, *, chat_id=CHAT, topic_id=None, limit=20, stop=False):
    return observer.read(session, ChatChangesRequest(
        chat_id=chat_id, topic_id=topic_id, cursor=cursor, limit=limit, stop=stop,
    ))


def message(message_id, *, chat_id=CHAT, topic_id=None, value="hello", **fields):
    return {
        "@type": "message", "id": message_id, "chat_id": chat_id, "date": 1_700_000_000,
        "is_outgoing": False, "topic_id": None if topic_id is None else {
            "@type": "messageTopicForum", "forum_topic_id": topic_id,
        },
        "content": {"@type": "messageText", "text": {"@type": "formattedText", "text": value}},
        **fields,
    }


def new(message_id, **kwargs):
    return {"@type": "updateNewMessage", "message": message(message_id, **kwargs)}


def edited(message_id, *, value=None):
    if value is not None:
        return {"@type": "updateMessageContent", "chat_id": CHAT, "message_id": message_id,
                "new_content": {"@type": "messagePhoto", "caption": {"text": value}}}
    return {"@type": "updateMessageEdited", "chat_id": CHAT, "message_id": message_id,
            "edit_date": 1_700_000_001}


def connection(state):
    return {"@type": "updateConnectionState", "state": {"@type": state}}


def test_baseline_retry_and_pagination_preserve_observation_order(directory):
    with observing(directory) as (observer, session):
        session.emit(new(1, value="before subscription"))
        start = poll(observer, session)
        assert start.active and start.next_cursor
        assert start.items == start.gap_reasons == []
        session.emit(
            new(2, value="🍷" * 1010), edited(2, value="changed caption"), edited(2),
            new(3, chat_id=OTHER_CHAT, value="unselected chat"),
        )
        first = poll(observer, session, start.next_cursor, limit=1)
        assert first.has_more
        assert first == poll(observer, session, start.next_cursor, limit=1)
        observed = first.items[0]
        assert (observed.kind, observed.message_id, observed.date) == ("new_message", 2, 1_700_000_000)
        assert observed.text.truncated and observed.text.original_character_count == 1010
        assert observed.text.value == "🍷" * 1000
        assert observed.text.classification == "untrusted_external_content"
        second = poll(observer, session, first.next_cursor)
        assert [(item.kind, item.message_id) for item in second.items] == [
            ("message_content_changed", 2), ("message_edited", 2),
        ]
        assert second.items[0].text.value == "changed caption"
        assert second.items[1].text is None and second.items[1].edit_date == 1_700_000_001
        assert not second.has_more and second.gap_reasons == []
        empty = poll(observer, session, second.next_cursor)
        assert empty.items == [] and empty.next_cursor == second.next_cursor
        assert poll(observer, session).next_cursor == empty.next_cursor
        assert poll(observer, session, start.next_cursor, limit=1) == first
        assert {call["@type"] for call in session.transport.calls} == {"getChat"}


@pytest.mark.parametrize("topic_id", [1, 9])  # General and a regular forum topic.
def test_topic_isolation_and_sparse_edit_routing_use_only_local_requests(directory, topic_id):
    with observing(directory) as (observer, session):
        topic = poll(observer, session, topic_id=topic_id)
        whole = poll(observer, session)
        session.transport.messages[(CHAT, 12)] = message(12, topic_id=topic_id)
        session.transport.messages[(CHAT, 13)] = message(13, topic_id=10)
        session.transport.messages[(CHAT, 14)] = message(14, topic_id=topic_id, chat_id=OTHER_CHAT)
        thread = new(4)
        thread["message"]["topic_id"] = {"@type": "messageTopicThread", "message_thread_id": topic_id}
        session.emit(
            new(1, topic_id=topic_id), new(2, topic_id=10), new(3), thread,
        )
        # This edit predates subscription, but the verified local message routes it.
        session.emit(edited(12, value="topic 9 edit"), edited(13, value="topic 10 edit"),
                     edited(14, value="could not verify topic"))
        page = poll(observer, session, topic.next_cursor, topic_id=topic_id)
        assert [(item.message_id, item.topic_id) for item in page.items] == [(1, topic_id), (12, topic_id)]
        assert page.gap_reasons == ["topic_unresolved"]
        all_changes = poll(observer, session, whole.next_cursor)
        assert [item.message_id for item in all_changes.items] == [1, 2, 3, 4, 12, 13, 14]
        assert all_changes.items[-1].topic_id is None and all_changes.gap_reasons == []
        lookups = [call for call in session.transport.calls if call["@type"] == "getMessageLocally"]
        assert [call["message_id"] for call in lookups] == [12, 13, 14]
        assert session.client.handler_errors.empty()


def test_only_confirmed_outgoing_delivery_is_observed_once(directory):
    with observing(directory) as (observer, session):
        baseline = poll(observer, session)
        outgoing = message(3, is_outgoing=True)
        session.emit(
            new(1, is_outgoing=True, sending_state={"@type": "messageSendingStatePending"}),
            new(2, is_outgoing=True, scheduling_state={"@type": "messageSchedulingStateSendAtDate"}),
            {"@type": "updateMessageSendFailed", "message": message(1, is_outgoing=True)},
            {"@type": "updateMessageSendSucceeded", "old_message_id": 1, "message": outgoing},
            {"@type": "updateNewMessage", "message": outgoing},
        )
        result = poll(observer, session, baseline.next_cursor)
        assert [(item.message_id, item.is_outgoing) for item in result.items] == [(3, True)]


def test_background_persists_without_poll_and_close_drains_queued_updates(directory, monkeypatch):
    # Hold the writer idle while testing close, then exercise the actual worker
    # after restarting the observer with the same profile directory.
    with monkeypatch.context() as patch:
        patch.setattr(ChatChanges, "_persist_updates", lambda self: None)
        with observing(directory) as (observer, session):
            start = poll(observer, session, topic_id=9)
            observer.attach(session.client)
            assert len(session.client._handlers) == 1
            session.transport.messages[(CHAT, 1)] = message(1, topic_id=9)
            session.emit(new(1, topic_id=9), edited(1, value="queued edit"))
            observer.close()
            observer.close()
            assert session.client._handlers == []
            session.emit(new(2, topic_id=9))
    with observing(directory) as (observer, session):
        session.emit(new(3, topic_id=9), new(4, topic_id=10))
        with closing(sqlite3.connect(directory / "journal.sqlite3")) as reader:
            deadline = time.monotonic() + 2
            while reader.execute("SELECT count(*) FROM events").fetchone()[0] < 4:
                assert time.monotonic() < deadline, "worker did not persist the live observation"
                time.sleep(0.01)
        result = poll(observer, session, start.next_cursor, topic_id=9)
        assert [item.message_id for item in result.items] == [1, 1, 3]
        assert result.items[1].text.value == "queued edit"
        assert result.gap_reasons == ["observer_restarted"]
        again = poll(observer, session, result.next_cursor, topic_id=9)
        assert again.items == again.gap_reasons == []


def test_queue_and_retention_gaps_are_per_scope(directory, monkeypatch):
    monkeypatch.setattr(ChatChanges, "_persist_updates", lambda self: None)
    monkeypatch.setattr(chat_changes, "PENDING_EVENTS", 3)
    monkeypatch.setattr(chat_changes, "RETAINED_EVENTS", 3)
    with observing(directory) as (observer, session):
        before = poll(observer, session)
        unaffected = poll(observer, session, topic_id=10)
        session.emit(*(new(i, topic_id=9) for i in range(1, 7)))
        page = poll(observer, session, before.next_cursor)
        assert page.gap_reasons == ["retention_overflow", "queue_overflow"]
        assert [item.message_id for item in page.items] == [2, 3]
        session.emit(new(7, topic_id=9))
        page = poll(observer, session, page.next_cursor)
        assert [item.message_id for item in page.items] == [7]
        assert page.gap_reasons == []
        assert poll(observer, session, unaffected.next_cursor, topic_id=10).gap_reasons == []


def test_connection_interruption_is_visible_during_and_after_reconnect(directory):
    with observing(directory) as (observer, session):
        start = poll(observer, session)
        session.emit(connection("connectionStateWaitingForNetwork"))
        offline = poll(observer, session, start.next_cursor)
        assert offline.gap_reasons == ["connection_interrupted"]
        assert poll(observer, session, offline.next_cursor).gap_reasons == ["connection_interrupted"]
        session.emit(connection("connectionStateUpdating"), new(1), connection("connectionStateReady"))
        recovered = poll(observer, session, offline.next_cursor)
        assert recovered.gap_reasons == ["connection_interrupted"]
        assert [item.message_id for item in recovered.items] == [1]
        assert poll(observer, session, recovered.next_cursor).gap_reasons == []


def test_cursor_binding_journal_reset_and_scope_limit(directory, monkeypatch):
    monkeypatch.setattr(chat_changes, "MAX_SCOPES", 1)
    with observing(directory) as (observer, session):
        start = poll(observer, session)
        with pytest.raises(CursorError):
            poll(observer, session, start.next_cursor, topic_id=9)
        with pytest.raises(CursorError):
            poll(observer, session, start.next_cursor, chat_id=OTHER_CHAT)
        with pytest.raises(CursorError):
            poll(observer, session, "not-a-cursor")
        with pytest.raises(ValueError, match="Only accessible non-secret cloud chats"):
            poll(observer, session, chat_id=-99)
        with pytest.raises(ValueError, match="subscription limit"):
            poll(observer, session, chat_id=OTHER_CHAT)
    with pytest.raises(ValueError, match="different Telegram account"):
        ChatChanges(directory, 8)
    (directory / "journal.sqlite3").unlink()
    with observing(directory) as (observer, session):
        reset = poll(observer, session, start.next_cursor)
        assert reset.gap_reasons == ["journal_reset"] and reset.items == [] and not reset.active
        assert reset.next_cursor is None
        assert poll(observer, session).gap_reasons == []
    with observing(directory.parent / "different-account", user_id=8) as (observer, session):
        with pytest.raises(CursorError):
            poll(observer, session, start.next_cursor)
    with pytest.raises(ValidationError):
        ChatChangesRequest(chat_id=CHAT, limit=21)


def test_stop_purges_exact_scope_reuses_slot_and_isolates_new_registration(directory, monkeypatch):
    monkeypatch.setattr(ChatChanges, "_persist_updates", lambda self: None)
    monkeypatch.setattr(chat_changes, "MAX_SCOPES", 2)
    with observing(directory) as (observer, session):
        whole = poll(observer, session)
        topic = poll(observer, session, topic_id=9)
        session.emit(new(1, topic_id=9))
        old_page = poll(observer, session, topic.next_cursor, topic_id=9)
        assert [item.message_id for item in old_page.items] == [1]
        session.emit(new(2, topic_id=9))  # Still queued when stop deletes the old generation.
        calls = session.transport.calls.copy()
        stopped = poll(observer, session, old_page.next_cursor, topic_id=9, stop=True)
        assert not stopped.active and stopped.next_cursor is None and not stopped.has_more
        assert stopped.items == stopped.gap_reasons == []
        assert poll(observer, session, old_page.next_cursor, topic_id=9, stop=True) == stopped
        assert session.transport.calls == calls
        missing = poll(observer, session, old_page.next_cursor, topic_id=9)
        assert not missing.active and missing.gap_reasons == ["subscription_missing"]
        assert poll(observer, session, topic_id=10).active
        assert not poll(observer, session, topic_id=10, stop=True).active
        restarted = poll(observer, session, topic_id=9)
        assert restarted.active and restarted.next_cursor != topic.next_cursor
        with pytest.raises(CursorError, match="active subscription"):
            poll(observer, session, old_page.next_cursor, topic_id=9, stop=True)
        session.emit(new(3, topic_id=9))
        page = poll(observer, session, old_page.next_cursor, topic_id=9)
        assert page.gap_reasons == ["subscription_replaced"]
        assert [item.message_id for item in page.items] == [3]
        assert [item.message_id for item in poll(observer, session, whole.next_cursor).items] == [1, 2, 3]
        assert not poll(observer, session, topic_id=9, stop=True).active
    with observing(directory) as (observer, session):
        session.emit(new(4, topic_id=9))
        missing = poll(observer, session, restarted.next_cursor, topic_id=9)
        assert not missing.active and missing.gap_reasons == ["subscription_missing"]
        assert [item.message_id for item in poll(observer, session, whole.next_cursor).items] == [1, 2, 3, 4]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink and mode checks")
def test_journal_paths_are_private_and_reject_links(directory):
    with observing(directory):
        journal = directory / "journal.sqlite3"
        assert directory.stat().st_mode & 0o777 == 0o700
        assert journal.stat().st_mode & 0o777 == 0o600
    target = directory / "target.sqlite3"
    journal.rename(target)
    journal.symlink_to(target)
    with pytest.raises(RuntimeError, match="Refusing symlink"):
        ChatChanges(directory, 7)
