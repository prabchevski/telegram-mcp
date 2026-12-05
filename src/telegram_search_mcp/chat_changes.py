"""Durable, bounded journal of updates observed by a verified local TDLib session."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import ChatId, Id, Limit, Request, TopicId, cloud_chat, fingerprint, text
from .platform_support import assert_private_path, ensure_private_dir, fsync_directory, open_private_file, reject_links
from .tdjson import TdClient

MAX_SCOPES = 32
RETAINED_EVENTS = 128  # Per scope, including gap markers.
PENDING_EVENTS = 256
MAX_LOCAL_LOOKUPS = 8  # Per batch, at most 0.25 seconds each.
MAX_TEXT = 1000

# 0 is the chat-wide scope. Each registration has its own generation.
Scope = tuple[int, int, str]
Gap = Literal[
    "observer_restarted", "connection_interrupted", "queue_overflow", "retention_overflow",
    "journal_reset", "subscription_missing", "subscription_replaced", "topic_unresolved",
]
Kind = Literal["new_message", "message_edited", "message_content_changed"]
_CURSOR = re.compile(r"1\.([a-f0-9]{32})\.([a-f0-9]{32})\.([a-f0-9]{24})\.(0|[1-9][0-9]{0,18})")
_NATIVE_EDITS: dict[str, Kind] = {
    "updateMessageEdited": "message_edited",
    "updateMessageContent": "message_content_changed",
}
_NATIVE_UPDATES = {*_NATIVE_EDITS, "updateNewMessage", "updateMessageSendSucceeded", "updateConnectionState"}


class ChatChangesRequest(Request):
    chat_id: ChatId
    topic_id: TopicId | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=112)
    limit: Limit = 20
    stop: bool = False


class ChatChange(OutputModel):
    kind: Kind
    chat_id: ChatId
    topic_id: TopicId | None = None
    message_id: Id
    date: int | None = None
    edit_date: int | None = None
    is_outgoing: bool | None = None
    content_type: str | None = None
    text: UntrustedText | None = None


class ChatChangesResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    coverage: Literal["observed_updates_only"] = "observed_updates_only"
    chat_id: ChatId
    topic_id: TopicId | None
    active: bool
    items: list[ChatChange] = Field(max_length=20)
    next_cursor: str | None
    has_more: bool
    gap_reasons: list[Gap]


@dataclass(frozen=True, slots=True)
class _Observation:
    scopes: tuple[Scope, ...]
    change: ChatChange | None = None
    gap: Gap | None = None


def _topic_id(message: dict) -> int | None:
    topic = message.get("topic_id") or {}
    value = topic.get("forum_topic_id")
    if topic.get("@type") == "messageTopicForum" and type(value) is int and 0 < value < 2**31:
        return value
    return None


def _content_fields(content: dict | None) -> dict:
    if not content:
        return {}
    kind = content.get("@type", "messageUnsupported")
    formatted = content.get("text") if kind == "messageText" else content.get("caption")
    value = (formatted or {}).get("text", "")
    return {"content_type": kind[:80], "text": text(value, MAX_TEXT)}


def _parse_cursor(cursor: str | None, digest: str) -> tuple[str, str, int] | None:
    if cursor is None:
        return None
    match = _CURSOR.fullmatch(cursor)
    if match is None or match[3] != digest or int(match[4]) >= 2**63:
        from .tdlib_backend import CursorError

        raise CursorError("Invalid chat changes cursor or changed account, chat, or topic")
    return match[1], match[2], int(match[4])


def _open_journal(directory: Path, user_id: int) -> tuple[sqlite3.Connection, str]:
    # The containing TDLib profile is already private and exclusively locked.
    assert_private_path(directory.parent, directory=True)
    reject_links(directory)
    if not directory.exists():
        ensure_private_dir(directory)
    assert_private_path(directory, directory=True)
    path = directory / "journal.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = directory / (path.name + suffix)
        reject_links(candidate)
        if candidate.exists():
            assert_private_path(candidate)
    if not path.exists():
        os.close(open_private_file(path, exclusive=True))
    db = sqlite3.connect(path, timeout=1, check_same_thread=False)
    try:
        db.execute("PRAGMA journal_mode = DELETE")
        db.execute("PRAGMA synchronous = FULL")
        db.execute("PRAGMA temp_store = MEMORY")
        db.execute("PRAGMA secure_delete = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS identity (
                slot INTEGER PRIMARY KEY CHECK (slot = 1), user_id INTEGER NOT NULL, journal TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scopes (
                chat_id INTEGER, topic_id INTEGER, generation TEXT NOT NULL, head INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, topic_id)
            );
            CREATE TABLE IF NOT EXISTS events (
                chat_id INTEGER, topic_id INTEGER, sequence INTEGER,
                new_message_id INTEGER, payload TEXT, gap TEXT,
                PRIMARY KEY (chat_id, topic_id, sequence)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS new_message ON events (chat_id, topic_id, new_message_id)
                WHERE new_message_id IS NOT NULL;
        """)
        with db:
            db.execute("INSERT OR IGNORE INTO identity VALUES (1, ?, ?)", (user_id, uuid4().hex))
            owner, journal = db.execute("SELECT user_id, journal FROM identity").fetchone()
            if owner != user_id:
                raise ValueError("Chat changes journal belongs to a different Telegram account")
        fsync_directory(directory)
        fsync_directory(directory.parent)
        return db, journal
    except BaseException:
        db.close()
        raise


class ChatChanges:
    """One observer per verified session, under that session's profile lock."""

    def __init__(self, directory: Path, user_id: int):
        if type(user_id) is not int or not 0 < user_id < 2**53:
            raise ValueError("Verified Telegram account ID required")
        self.user_id = user_id
        self._lock = threading.Lock()  # Journal and lifecycle. Never taken by the receiver.
        self._condition = threading.Condition()  # Receiver queue and its subscription snapshot.
        self._pending: deque[_Observation] = deque()
        self._overflow: set[Scope] = set()
        self._accepting = False
        self._connection_interrupted = False
        self._client: TdClient | None = None
        self._worker: threading.Thread | None = None
        self._closed = False
        self._failure: Exception | None = None
        self._db, self._journal = _open_journal(directory, user_id)
        self._scopes: dict[int, tuple[Scope, ...]] = {}
        for scope in self._db.execute("SELECT chat_id, topic_id, generation FROM scopes"):
            self._scopes[scope[0]] = (*self._scopes.get(scope[0], ()), scope)

    def attach(self, client: TdClient) -> None:
        """Attach once the client account is verified and before servicing polls."""
        with self._lock:
            if self._closed or client is None or (self._client is not None and client is not self._client):
                raise RuntimeError("Chat changes observer requires its own live Telegram session")
            if client is self._client:
                return
            self._apply([_Observation(scopes, gap="observer_restarted") for scopes in self._scopes.values()], set())
            with self._condition:
                self._accepting = True
            client.add_update_handler(self._update)
            self._client = client
            worker = threading.Thread(target=self._persist_updates, name="telegram-chat-changes", daemon=True)
            worker.start()
            self._worker = worker

    def close(self) -> None:
        """Stop callbacks and flush accepted updates before TDLib itself closes."""
        try:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                with self._condition:
                    self._accepting = False
                    self._condition.notify_all()
                try:
                    if self._client is not None:
                        self._client.remove_update_handler(self._update)
                    self._flush()
                finally:
                    self._db.close()
        finally:
            if self._worker is not None:
                self._worker.join()

    def read(self, session, request: ChatChangesRequest) -> ChatChangesResult:
        if session.user_id != self.user_id or session.client is None or session.client is not self._client:
            raise ValueError("Chat changes observer belongs to a different Telegram session")
        key = (request.chat_id, request.topic_id or 0)
        digest = fingerprint({"kind": "chat_changes", "chat_id": request.chat_id, "topic_id": request.topic_id}, self.user_id)
        cursor = _parse_cursor(request.cursor, digest)
        if not request.stop:
            # getChat is an offline TDLib request for the linked user session.
            # Stopping a local subscription needs no native request.
            chat = cloud_chat(session, request.chat_id)
            if chat.get("id") != request.chat_id:
                raise ValueError("Telegram returned a different chat")
            if request.topic_id is not None and chat["type"]["@type"] == "chatTypeBasicGroup":
                raise ValueError("Basic groups do not have forum topics")
        with self._lock:
            if self._closed:
                raise RuntimeError("Chat changes observer is closed")
            row = self._db.execute("SELECT generation, head FROM scopes WHERE chat_id = ? AND topic_id = ?", key).fetchone()
            if request.stop:
                self._stop(key, row, cursor)
                return _inactive(request, [])
            gaps: list[Gap] = []
            if cursor is not None and cursor[0] != self._journal:
                gaps.append("journal_reset")
            if row is None and cursor is not None:
                return _inactive(request, gaps or ["subscription_missing"])
            self._flush()
            if row is None:
                generation = self._register(key)
                head = 0
            else:
                generation = row[0]
                head = self._db.execute("SELECT head FROM scopes WHERE chat_id = ? AND topic_id = ?", key).fetchone()[0]
            if cursor is None:
                position = head
            elif gaps or cursor[1] != generation:
                gaps = gaps or ["subscription_replaced"]
                position = 0
            else:
                position = cursor[2]
            if position > head:
                from .tdlib_backend import CursorError

                raise CursorError("Chat changes cursor is ahead of the journal")
            rows = self._db.execute(
                "SELECT sequence, payload, gap FROM events WHERE chat_id = ? AND topic_id = ? "
                "AND sequence > ? ORDER BY sequence LIMIT ?",
                (*key, position, request.limit + 1),
            ).fetchall()
            if rows and rows[0][0] > position + 1:
                gaps.append("retention_overflow")
            items = []
            for position, payload, gap in rows[:request.limit]:
                if gap is not None:
                    gaps.append(gap)
                else:
                    items.append(ChatChange.model_validate_json(payload))
            with self._condition:
                if self._connection_interrupted:
                    gaps.append("connection_interrupted")
            return ChatChangesResult(
                chat_id=request.chat_id, topic_id=request.topic_id, active=True, items=items,
                next_cursor=f"1.{self._journal}.{generation}.{digest}.{position}",
                has_more=len(rows) > request.limit, gap_reasons=list(dict.fromkeys(gaps)),
            )

    def _register(self, key: tuple[int, int]) -> str:
        if sum(map(len, self._scopes.values())) >= MAX_SCOPES:
            raise ValueError("Local chat changes subscription limit reached")
        generation = uuid4().hex
        scope = (*key, generation)
        with self._db:
            self._db.execute("INSERT INTO scopes (chat_id, topic_id, generation) VALUES (?, ?, ?)", scope)
        # Publish only after committing. The receiver captures memberships at
        # enqueue time, so earlier queued observations cannot enter this scope.
        with self._condition:
            self._scopes[scope[0]] = (*self._scopes.get(scope[0], ()), scope)
        return generation

    def _stop(self, key: tuple[int, int], row: tuple[str, int] | None, cursor: tuple[str, str, int] | None) -> None:
        if row is None:
            return
        generation, head = row
        if cursor is not None and (cursor[:2] != (self._journal, generation) or cursor[2] > head):
            from .tdlib_backend import CursorError

            raise CursorError("Chat changes cursor does not match the active subscription")
        with self._db:
            self._db.execute("DELETE FROM events WHERE chat_id = ? AND topic_id = ?", key)
            self._db.execute("DELETE FROM scopes WHERE chat_id = ? AND topic_id = ?", key)
        chat_id, _ = key
        with self._condition:
            remaining = tuple(scope for scope in self._scopes[chat_id] if scope[2] != generation)
            if remaining:
                self._scopes[chat_id] = remaining
            else:
                del self._scopes[chat_id]

    def _update(self, update: dict) -> None:
        native_kind = update.get("@type")
        if native_kind not in _NATIVE_UPDATES:
            return
        with self._condition:
            if not self._accepting:
                return
            if native_kind == "updateConnectionState":
                interrupted = (update.get("state") or {}).get("@type") != "connectionStateReady"
                if interrupted != self._connection_interrupted:
                    scopes = tuple(scope for scopes in self._scopes.values() for scope in scopes)
                    self._enqueue(_Observation(scopes, gap="connection_interrupted"))
                self._connection_interrupted = interrupted
                return
            if native_kind in _NATIVE_EDITS:
                chat_id, message_id = update.get("chat_id"), update.get("message_id")
                scopes = self._scopes.get(chat_id, ())
                if scopes:
                    self._enqueue(_Observation(scopes, ChatChange(
                        kind=_NATIVE_EDITS[native_kind], chat_id=chat_id, message_id=message_id,
                        edit_date=update.get("edit_date") or None,
                        **_content_fields(update.get("new_content")),
                    )))
                return
            message = update.get("message") or {}
            chat_id = message.get("chat_id")
            if chat_id not in self._scopes or message.get("sending_state") or message.get("scheduling_state"):
                return
            topic_id = _topic_id(message)
            scopes = tuple(scope for scope in self._scopes[chat_id] if scope[1] in (0, topic_id))
            if scopes:
                self._enqueue(_Observation(scopes, ChatChange(
                    kind="new_message", chat_id=chat_id, topic_id=topic_id, message_id=message["id"],
                    date=message.get("date") or None, edit_date=message.get("edit_date") or None,
                    is_outgoing=message.get("is_outgoing"), **_content_fields(message.get("content")),
                )))

    def _enqueue(self, observation: _Observation) -> None:
        if not observation.scopes:
            return
        if len(self._pending) >= PENDING_EVENTS:
            self._overflow.update(observation.scopes)
        else:
            self._pending.append(observation)
        self._condition.notify()

    def _persist_updates(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or not self._accepting)
                if not self._accepting:
                    return
            with self._lock:
                if self._closed:
                    return
                try:
                    self._flush()
                except RuntimeError:
                    # A poll or close surfaces the storage error. Older cursors
                    # get a restart marker when a replacement observer attaches.
                    return

    def _flush(self) -> None:
        if self._failure is not None:
            raise RuntimeError("Unable to persist the local chat changes journal") from self._failure
        with self._condition:
            pending = list(self._pending)
            self._pending.clear()
            overflow, self._overflow = self._overflow, set()
        try:
            self._apply(pending, overflow)
        except Exception as exc:
            self._failure = exc
            raise RuntimeError("Unable to persist the local chat changes journal") from exc

    def _apply(self, pending: list[_Observation], overflow: set[Scope]) -> None:
        active = {scope for scopes in self._scopes.values() for scope in scopes}
        overflow.intersection_update(active)
        affected = set()
        topic_lookups: dict[tuple[int, int], tuple[bool, int | None]] = {}
        with self._db:
            for observation in pending:
                scopes = tuple(scope for scope in observation.scopes if scope in active)
                change, gap = observation.change, observation.gap
                if change is not None and change.kind != "new_message" and any(scope[1] for scope in scopes):
                    key = (change.chat_id, change.message_id)
                    if key not in topic_lookups and len(topic_lookups) < MAX_LOCAL_LOOKUPS:
                        topic_lookups[key] = self._local_topic(*key)
                    found, topic_id = topic_lookups.get(key, (False, None))
                    if found:
                        change = change.model_copy(update={"topic_id": topic_id})
                        scopes = tuple(scope for scope in scopes if scope[1] in (0, topic_id))
                    else:
                        for scope in scopes:
                            if scope[1]:
                                self._append(scope, gap="topic_unresolved")
                                affected.add(scope)
                        scopes = tuple(scope for scope in scopes if not scope[1])
                payload = change.model_dump_json() if change is not None else None
                new_id = change.message_id if change is not None and change.kind == "new_message" else None
                for scope in scopes:
                    self._append(scope, payload=payload, gap=gap, new_id=new_id)
                    affected.add(scope)
            for scope in overflow:
                self._append(scope, gap="queue_overflow")
            for scope in affected | overflow:
                key = scope[:2]
                self._db.execute(
                    "DELETE FROM events WHERE chat_id = ? AND topic_id = ? AND sequence <= "
                    "(SELECT head - ? FROM scopes WHERE chat_id = ? AND topic_id = ?)",
                    (*key, RETAINED_EVENTS, *key),
                )

    def _local_topic(self, chat_id: int, message_id: int) -> tuple[bool, int | None]:
        if self._client is None or not self._client.is_running:
            return False, None
        try:
            message = self._client.request({
                "@type": "getMessageLocally", "chat_id": chat_id, "message_id": message_id,
            }, timeout=0.25)
        except (TimeoutError, RuntimeError):
            return False, None
        if message.get("@type") != "message" or message.get("chat_id") != chat_id or message.get("id") != message_id:
            return False, None
        return True, _topic_id(message)

    def _append(self, scope: Scope, *, payload: str | None = None, gap: Gap | None = None,
                new_id: int | None = None) -> None:
        key = scope[:2]
        result = self._db.execute(
            "INSERT OR IGNORE INTO events "
            "SELECT chat_id, topic_id, head + 1, ?, ?, ? FROM scopes WHERE chat_id = ? AND topic_id = ?",
            (new_id, payload, gap, *key),
        )
        if result.rowcount:
            self._db.execute("UPDATE scopes SET head = head + 1 WHERE chat_id = ? AND topic_id = ?", key)


def _inactive(request: ChatChangesRequest, gaps: list[Gap]) -> ChatChangesResult:
    return ChatChangesResult(chat_id=request.chat_id, topic_id=request.topic_id, active=False,
                             items=[], next_cursor=None, has_more=False, gap_reasons=gaps)
