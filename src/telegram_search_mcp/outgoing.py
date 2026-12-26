"""Account-bound outgoing drafts and durable at-most-once dispatch through TDLib 1.8.

The ledger is persisted before sendMessage. Uncertain results are never re-sent.
Text and immutable file snapshots stay local until the separate send operation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path
from typing import Any

from .paths import ensure_private_dir
from .platform_support import open_owned_readonly, open_private_file, fsync_directory
from .policy import _assert_private_file, _atomic_private_json
from .tdjson import TdlibError

MAX_FILE_BYTES = 12 * 1024 * 1024
DRAFT_TTL = 24 * 3600
ID_PATTERN = r"^[0-9a-f]{32}$"
FINAL_STATES = {"sent", "failed", "scheduled"}
LOG = logging.getLogger(__name__)
# Exact source-owned TDLib reasons only. Even an uppercase-looking string can
# contain private input; never return or persist arbitrary exception messages.
_SAFE_SEND_ERRORS = frozenset({
    "InputFile is not specified", "Can't access the chat", "Message not found",
    "Message to be replied not found", "Message caption is too long",
    "CHAT_WRITE_FORBIDDEN", "CHAT_ADMIN_REQUIRED", "CHANNEL_PRIVATE",
    "USER_BANNED_IN_CHANNEL", "PEER_ID_INVALID", "MESSAGE_ID_INVALID",
    "REPLY_MESSAGE_ID_INVALID", "MESSAGE_THREAD_INVALID", "TOPIC_CLOSED",
    "MESSAGE_TOO_LONG", "MEDIA_CAPTION_TOO_LONG", "CAPTION_TOO_LONG",
    "FILE_PART_INVALID", "FILE_PARTS_INVALID", "FILE_PART_MISSING",
    "FILE_PART_EMPTY", "FILE_SIZE_EMPTY", "FILE_TOO_BIG", "FILE_UPLOAD_RESTART",
    "MEDIA_INVALID", "DOCUMENT_INVALID", "DOCUMENT_EMPTY", "DOCUMENT_EXT_INVALID",
    "AUTH_KEY_UNREGISTERED", "AUTH_KEY_INVALID", "SESSION_REVOKED", "SESSION_EXPIRED",
})


def _native_error(value: Any) -> dict | None:
    """Read current and legacy failure shapes without retaining their contents."""
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("error"), dict):
        return value["error"]
    if "error_code" in value or "error_message" in value:
        return {"code": value.get("error_code"), "message": value.get("error_message")}
    return None


def _record_failure(value: dict, error: dict | None, *, outcome: str, advice: str) -> None:
    code = error.get("code") if error else None
    code = code if type(code) is int and -(2**31) <= code < 2**31 else None
    # TDLib explicitly forbids processing/displaying the message for code 406.
    reason = error.get("message") if error and code != 406 else None
    if not isinstance(reason, str) or reason not in _SAFE_SEND_ERRORS:
        reason = "TDLib error details redacted" if error else None
    value.update(error_code=code, error_message=reason)
    diagnostic = f" (TDLib {code if code is not None else 'error'}: {reason})" if error else ""
    # Keep the public shape compatible with already-running 0.11 proxies, whose
    # result models reject unknown keys. Structured diagnostics stay in the ledger.
    value["detail"] = f"{outcome}{diagnostic}; {advice}"
    LOG.warning("telegram_send_failure code=%s reason=%s", code, reason)


def valid_id(value: str) -> None:
    if not isinstance(value, str) or re.fullmatch(ID_PATTERN, value) is None:
        raise ValueError("draft_id must be a new UUID as 32 lowercase hexadecimal characters")


def validate_content(text: str, file_path: str | None) -> None:
    if not isinstance(text, str) or (file_path is None and not text.strip()):
        raise ValueError("A nonblank message or a file is required")
    limit = 1024 if file_path is not None else 4096
    try:
        length = len(text.encode("utf-16-le")) // 2
    except UnicodeError as exc:
        raise ValueError("Invalid message text") from exc
    if "\x00" in text or length > limit:
        raise ValueError(f"Text exceeds {limit} UTF-16 characters or contains NUL")
    if file_path is not None and (not isinstance(file_path, str) or not Path(file_path).is_absolute() or len(file_path) > 4096):
        raise ValueError("file_path must be an absolute local path")


def resolve_recipient(session: Any, recipient: str) -> dict[str, Any]:
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}", recipient):
        chat = session.request({"@type": "searchPublicChat", "username": recipient[1:]})
    elif re.fullmatch(r"-?[1-9][0-9]{0,18}", recipient) and -(2**63) < int(recipient) < 2**63:
        chat = session.get_chat(int(recipient))
    elif recipient == "self":
        chat = session.request({"@type": "createPrivateChat", "user_id": session.user_id, "force": False})
    else:
        raise ValueError("recipient must be an exact @username, known numeric chat ID, or self")
    if chat.get("@type") != "chat" or chat.get("type", {}).get("@type") not in {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}:
        raise ValueError("Recipient must be an accessible non-secret cloud chat")
    return chat


class Outbox:
    def __init__(self, directory: Path, user_id: int) -> None:
        ensure_private_dir(directory)
        self.directory = directory
        self.user_id = user_id
        self.lock = threading.RLock()
        self.changed = threading.Event()
        self.client: Any = None
        self.early: dict[tuple[int, int], dict] = {}
        self.pending: dict[tuple[int, int], str] = {}
        for entry in directory.iterdir():
            if re.fullmatch(ID_PATTERN, entry.name) and (entry / "state.json").exists():
                value = self._load(entry.name)
                if value["status"] == "pending" and value.get("message_id"):
                    self.pending[(value["chat_id"], value["message_id"])] = entry.name

    def attach(self, client: Any) -> None:
        if client is not self.client:
            if self.client is not None:
                self.client.remove_update_handler(self._update)
            client.add_update_handler(self._update)
            self.client = client

    def _load(self, draft_id: str) -> dict:
        valid_id(draft_id)
        folder = self.directory / draft_id
        if folder.is_symlink() or folder.resolve() != folder:
            raise ValueError("Unsafe outgoing draft directory")
        path = folder / "state.json"
        if not path.exists():
            raise ValueError("Outgoing draft not found")
        _assert_private_file(path)
        if path.stat().st_size > 65536:
            raise ValueError("Invalid outgoing draft")
        value = json.loads(path.read_text(encoding="utf-8"))
        if value["user_id"] != self.user_id or value["draft_id"] != draft_id:
            raise ValueError("Outgoing draft belongs to a different Telegram account")
        return value

    def _save(self, value: dict) -> None:
        folder = self.directory / value["draft_id"]
        _atomic_private_json(folder / "state.json", value)
        # Persist the rename, not just the file contents, before an external send.
        fsync_directory(folder)

    @staticmethod
    def public(value: dict) -> dict:
        return {key: value.get(key) for key in (
            "draft_id", "status", "chat_id", "chat_title", "text", "file_name",
            "file_size", "file_sha256", "message_id", "detail", "reply_to_message_id", "topic_id", "scheduled_at",
            "reply_quote", "silent",
        )}

    def prepare(self, session: Any, *, draft_id: str, recipient: str, text: str, file_path: str | None,
                reply_to_message_id: int | None = None, topic_id: int | None = None, schedule_at: str | None = None,
                reply_quote: str | None = None, silent: bool = False, _spec: dict | None = None, _relay: dict | None = None, _poll: dict | None = None,
                _checklist: dict | None = None) -> dict:
        valid_id(draft_id)
        validate_content(text, file_path)
        from .navigation import timestamp
        for name, identifier in (("reply_to_message_id", reply_to_message_id), ("topic_id", topic_id)):
            if identifier is not None and (type(identifier) is not int or not 0 < identifier < (2**31 if name == "topic_id" else 2**53)):
                raise ValueError("Invalid " + name)
        from .reply_quotes import validate_quote
        validate_quote(reply_quote, reply_to_message_id)
        if type(silent) is not bool:
            raise ValueError("Invalid silent")
        scheduled_at = timestamp(schedule_at)
        spec = {"recipient": recipient, "text": text, "file_path": file_path}
        # Preserve old preparation identity when all new options are omitted.
        if reply_to_message_id is not None or topic_id is not None or schedule_at is not None:
            spec.update(reply_to_message_id=reply_to_message_id, topic_id=topic_id, schedule_at=schedule_at)
        if reply_quote is not None:
            spec["reply_quote"] = reply_quote
        if silent:
            spec["silent"] = True
        if _relay is not None:
            if _spec is None or file_path is not None or any(option is not None for option in
                    (reply_to_message_id, topic_id, schedule_at)):
                raise ValueError("Invalid internal relay draft")
            spec = _spec
        checklist = None
        if _checklist is not None:
            from .checklists import ChecklistDraft
            checklist = ChecklistDraft.model_validate(_checklist)
            if _relay or _poll or file_path or text != checklist.title:
                raise ValueError("Invalid checklist draft")
            spec = {"chat_id": int(recipient), "checklist": checklist.model_dump()}
        poll = None
        if _poll is not None:
            from .poll_writes import PollDraft
            poll = PollDraft.model_validate(_poll)
            if _relay is not None or file_path is not None or text != poll.question:
                raise ValueError("Invalid internal poll draft")
            spec = {"chat_id": int(recipient), "poll": poll.model_dump()}
        with self.lock:
            if (self.directory / draft_id).exists():
                previous = self._load(draft_id)
                if previous["spec"] != spec:
                    raise ValueError("draft_id already belongs to different content; never reuse it for another message")
                return self.public(previous)
        # TDLib dispatches updates on its receiver thread. Do not hold the outbox
        # lock across RPCs: an unrelated send update must not block their responses.
        _validate_schedule(scheduled_at)
        chat = resolve_recipient(session, recipient)
        if checklist is not None:
            checklist.check(session, chat, spec["chat_id"])
        if poll is not None:
            from .poll_writes import validate_poll_target
            validate_poll_target(session, chat, spec["chat_id"], poll)
        from .chat_drafts import reply
        reply(session, chat["id"], reply_to_message_id, topic_id, reply_quote)
        if topic_id:
            session.request({"@type": "getForumTopic", "chat_id": chat["id"], "forum_topic_id": topic_id})
        with self.lock:
            if (self.directory / draft_id).exists():
                previous = self._load(draft_id)
                if previous["spec"] != spec:
                    raise ValueError("draft_id already belongs to different content; never reuse it for another message")
                return self.public(previous)
            unfinished = 0
            for p in self.directory.iterdir():
                if not re.fullmatch(ID_PATTERN, p.name) or not (p / "state.json").exists():
                    continue
                old = self._load(p.name)
                if old["status"] == "prepared" and time.time() - old["created_at"] > DRAFT_TTL:
                    old.update(status="failed", detail="Local draft expired without being sent")
                    self._save(old)
                    if old["file_name"]:
                        (p / old["file_name"]).unlink(missing_ok=True)
                elif old["status"] not in FINAL_STATES:
                    unfinished += 1
            if unfinished >= 32:
                raise ValueError("Too many unfinished outgoing drafts; review the local outbox")
            folder = self.directory / draft_id
            ensure_private_dir(folder)
            try:
                value = {"draft_id": draft_id, "user_id": self.user_id, "status": "prepared", "spec": spec,
                         "chat_id": int(chat["id"]), "chat_title": str(chat.get("title", ""))[:256],
                         "text": text, "file_name": None, "file_size": None, "file_sha256": None,
                         "reply_to_message_id": reply_to_message_id, "topic_id": topic_id, "scheduled_at": scheduled_at,
                         "reply_quote": reply_quote, "silent": silent or None,
                         "message_id": None, "detail": "Prepared locally; nothing sent", "created_at": time.time(),
                         "error_code": None, "error_message": None}
                if _relay is not None:
                    value["relay"] = _relay
                if checklist is not None:
                    value["checklist"] = checklist.model_dump()
                if poll is not None:
                    value["poll"] = poll.model_dump()
                if file_path is not None:
                    path = Path(file_path)
                    if path.resolve() != path or path.name == "state.json" or len(path.name.encode()) > 200:
                        raise ValueError("File must not traverse symlinks and must have a safe filename")
                    try:
                        fd = open_owned_readonly(path)
                    except RuntimeError as exc:
                        raise ValueError("Attachment must be a regular file owned by the current user") from exc
                    with os.fdopen(fd, "rb") as source:
                        info = os.fstat(source.fileno())
                        if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= MAX_FILE_BYTES:
                            raise ValueError("Attachment must be a nonempty regular file up to 12 MiB")
                        digest = hashlib.sha256()
                        size = 0
                        target_fd = open_private_file(folder / path.name, exclusive=True)
                        with os.fdopen(target_fd, "wb") as target:
                            while chunk := source.read(65536):
                                size += len(chunk)
                                if size > MAX_FILE_BYTES:
                                    raise ValueError("Attachment grew beyond 12 MiB")
                                digest.update(chunk)
                                target.write(chunk)
                            target.flush()
                            os.fsync(target.fileno())
                        after = os.fstat(source.fileno())
                        if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns) or size != info.st_size:
                            raise ValueError("Attachment changed while preparing; prepare it again")
                    value.update(file_name=path.name, file_size=size, file_sha256=digest.hexdigest())
                self._save(value)
                fsync_directory(self.directory)
                return self.public(value)
            except BaseException:
                shutil.rmtree(folder)
                raise

    def _finish(self, value: dict, message: dict, *, failed: bool = False, error: dict | None = None) -> None:
        if message.get("chat_id") != value["chat_id"] or not message.get("is_outgoing"):
            raise ValueError("Outgoing message response did not match the recipient")
        scheduled = bool(message.get("scheduling_state"))
        value.update(status="failed" if failed else "scheduled" if scheduled else "sent", message_id=int(message["id"]),
                     detail="Telegram confirmed failure; no automatic retry" if failed else
                     "Telegram accepted the schedule; delivery is not yet confirmed" if scheduled else "Telegram confirmed sending")
        if value.get("reply_quote") and not failed:
            from .reply_quotes import quoted_text
            confirmed = quoted_text(message.get("reply_to")) == value["reply_quote"]
            value["detail"] += "; quote confirmed" if confirmed else "; Telegram did not confirm the quote, check the message"
        if failed:
            _record_failure(value, error if error is not None else _native_error(message.get("sending_state")),
                            outcome="Telegram confirmed failure", advice="no automatic retry")
        self._save(value)
        for key, draft_id in tuple(self.pending.items()):
            if draft_id == value["draft_id"]:
                self.pending.pop(key, None)
        if value["file_name"]:
            (self.directory / value["draft_id"] / value["file_name"]).unlink(missing_ok=True)

    def _update(self, event: dict) -> None:
        if event.get("@type") not in {"updateMessageSendSucceeded", "updateMessageSendFailed"}:
            return
        message = event.get("message", {})
        key = (message.get("chat_id"), event.get("old_message_id"))
        with self.lock:
            draft_id = self.pending.get(key)
            if draft_id is None:
                if len(self.early) >= 64:
                    self.early.pop(next(iter(self.early)))
                self.early[key] = event
                return
            value = self._load(draft_id)
            if value["status"] in FINAL_STATES:
                self.pending.pop(key, None)
                return
            self._finish(value, message, failed=event["@type"] == "updateMessageSendFailed", error=_native_error(event))
            self.pending.pop(key, None)
            self.changed.set()

    def send(self, session: Any, *, draft_id: str, wait_seconds: float = 15.0) -> dict:
        # Backend operation serialization protects dispatch; this lock also protects
        # receiver callbacks. Never hold it while waiting for a TDLib response.
        with self.lock:
            value = self._load(draft_id)
            if value["status"] != "prepared":
                return self.public(value)
        from .chat_drafts import reply
        from .navigation import topic
        reply_to = reply(session, value["chat_id"], value.get("reply_to_message_id"), value.get("topic_id"),
                         value.get("reply_quote"))
        relay_payload = None
        if value.get("relay"):
            from .relaying import dispatch_payload
            relay_payload = dispatch_payload(session, value)
        native_checklist = None
        if "checklist" in value or "checklist" in value["spec"]:
            from .checklists import ChecklistDraft
            checklist = ChecklistDraft.model_validate(value["checklist"])
            if value["spec"] != {"chat_id": value["chat_id"], "checklist": checklist.model_dump()}:
                raise ValueError("Checklist draft changed")
            checklist.check(session, session.get_chat(value["chat_id"]), value["chat_id"])
            native_checklist = checklist.content()
        native_poll = None
        if value.get("poll"):
            from .poll_writes import PollDraft, poll_content, validate_poll_target
            poll = PollDraft.model_validate(value["poll"])
            if value["spec"] != {"chat_id": value["chat_id"], "poll": poll.model_dump()}:
                raise ValueError("Poll draft differs from its reviewed recipient or content")
            validate_poll_target(session, session.get_chat(value["chat_id"]), value["chat_id"], poll)
            native_poll = poll_content(poll)
        with self.lock:
            value = self._load(draft_id)
            if value["status"] != "prepared":
                return self.public(value)
            if time.time() - value["created_at"] > DRAFT_TTL:
                raise ValueError("Draft expired; prepare a new reviewed message")
            _validate_schedule(value.get("scheduled_at"))
            content = {"@type": "inputMessageText", "text": {"@type": "formattedText", "text": value["text"], "entities": []},
                       "link_preview_options": {"@type": "linkPreviewOptions", "is_disabled": True}, "clear_draft": False}
            if value["file_name"]:
                path = self.directory / draft_id / value["file_name"]
                _assert_private_file(path)
                if path.stat().st_size != value["file_size"] or hashlib.sha256(path.read_bytes()).hexdigest() != value["file_sha256"]:
                    raise ValueError("Prepared attachment changed; prepare a new reviewed draft")
                # TDLib 1.8.73: inputMessageDocument.document is inputDocument,
                # whose document field is the InputFile (not an InputFile here).
                content = {"@type": "inputMessageDocument", "document": {
                    "@type": "inputDocument", "document": {"@type": "inputFileLocal", "path": str(path)},
                    "thumbnail": None, "disable_content_type_detection": True}, "caption": content["text"]}
            if native_checklist is not None:
                content = native_checklist
            if native_poll is not None:
                content = native_poll
            value.update(status="unknown", detail="Dispatch may have started; do not resend with a new draft ID")
            self._save(value)
        try:
            message = session.request(relay_payload or {"@type": "sendMessage", "chat_id": value["chat_id"], "topic_id": topic(value.get("topic_id")),
                                       "reply_to": reply_to, "options": {"@type": "messageSendOptions", "disable_notification": value.get("silent") is True,
                                       "from_background": False, "scheduling_state": ({"@type": "messageSchedulingStateSendAtDate",
                                       "send_date": value["scheduled_at"], "repeat_period": 0} if value.get("scheduled_at") else None)}, "reply_markup": None,
                                       "input_message_content": content}, timeout=30.0)
            if relay_payload and relay_payload["@type"] == "forwardMessages":
                messages = message.get("messages") if message.get("@type") == "messages" else None
                message = messages[0] if isinstance(messages, list) and len(messages) == 1 and isinstance(messages[0], dict) else {}
        except TdlibError as exc:
            with self.lock:
                uncertain = exc.code in {-1, 408} or 500 <= exc.code < 600
                value.update(status="unknown" if uncertain else "failed")
                _record_failure(value, {"code": exc.code, "message": exc.message},
                                outcome="Telegram send outcome unknown" if uncertain else "Telegram rejected the send",
                                advice="check this draft ID; do not resend with a new draft ID" if uncertain else "no automatic retry")
                self._save(value)
                if value["file_name"] and not uncertain:
                    (self.directory / draft_id / value["file_name"]).unlink(missing_ok=True)
            return self.public(value)
        except (TimeoutError, RuntimeError):
            return self.public(value)
        with self.lock:
            if (message.get("@type") != "message" or message.get("chat_id") != value["chat_id"]
                    or not message.get("is_outgoing")
                    or (native_checklist is not None and (message.get("content") or {}).get("@type") != "messageChecklist")
                    or (native_poll is not None and (message.get("content") or {}).get("@type") != "messagePoll")):
                return self.public(value)
            state = (message.get("sending_state") or {}).get("@type")
            if state is None or state == "messageSendingStateFailed":
                self._finish(value, message, failed=state is not None)
                return self.public(value)
            value.update(status="pending", message_id=int(message["id"]), detail="Telegram is sending; query status using this draft ID")
            self._save(value)
            key = (value["chat_id"], value["message_id"])
            self.pending[key] = draft_id
            if event := self.early.pop(key, None):
                self._update(event)
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            with self.lock:
                value = self._load(draft_id)
                if value["status"] != "pending":
                    return self.public(value)
                self.changed.clear()
            self.changed.wait(min(0.25, max(0, deadline - time.monotonic())))
        return self.status(session, draft_id=draft_id)

    def status(self, session: Any, *, draft_id: str) -> dict:
        with self.lock:
            value = self._load(draft_id)
        if value["status"] == "pending":
            try:
                message = session.request({"@type": "getMessage", "chat_id": value["chat_id"], "message_id": value["message_id"]}, timeout=5.0)
                with self.lock:
                    value = self._load(draft_id)
                    if value["status"] == "pending" and message.get("@type") == "message":
                        state = (message.get("sending_state") or {}).get("@type")
                        if state is None or state == "messageSendingStateFailed":
                            self._finish(value, message, failed=state is not None)
            except (TdlibError, TimeoutError):
                # A missing temporary ID is not proof of failure or success.
                pass
        with self.lock:
            return self.public(self._load(draft_id))


def _validate_schedule(when: int | None) -> None:
    if when is not None and not time.time() + 60 <= when <= time.time() + 366 * 86400:
        raise ValueError("schedule_at must be at least 60 seconds and at most 366 days in the future; expired schedules are never sent immediately")
