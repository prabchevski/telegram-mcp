"""Reviewed changes to one persistent entry in TDLib 1.8.67's scheduled queue.

TDLib exposes no conditional mutation or forced fresh queue read. The final
queue check catches observed changes. Cancellation dispatches only a server
scheduled ID, and absence after acknowledgment establishes queue removal,
without establishing that delivery lost the race.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from .editing import _digest, _stable
from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import ChatId, Id, Request, text, timestamp
from .outgoing import _validate_schedule
from .paths import ensure_private_dir
from .platform_support import acquire_file_lock, fsync_directory, open_private_file
from .policy import _assert_private_file, _atomic_private_json
from .tdjson import TdlibError

PREVIEW_TTL = 300
MAX_RECORD_BYTES = 16 * 1024
AT_DATE = "messageSchedulingStateSendAtDate"
WHEN_ONLINE = "messageSchedulingStateSendWhenOnline"
AFTER_VIDEO = "messageSchedulingStateSendWhenVideoProcessed"
OPERATION_ID_PATTERN = r"^[0-9a-f]{32}$"
OperationId = Annotated[str, Field(strict=True, pattern=OPERATION_ID_PATTERN)]
UnixTime = Annotated[int, Field(strict=True, gt=0, lt=2**31)]
LocalTime = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ScheduledEditRequest(Request):
    operation_id: OperationId


class PrepareScheduledEditRequest(ScheduledEditRequest):
    chat_id: ChatId
    message_id: Id
    action: Literal["reschedule", "cancel"]
    schedule_at: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def check_schedule(self):
        if self.action == "reschedule":
            if self.schedule_at is None:
                raise ValueError("A reschedule requires schedule_at")
            timestamp(self.schedule_at)
        elif self.schedule_at is not None:
            raise ValueError("Cancellation does not accept schedule_at")
        return self


class _Schedule(OutputModel):
    kind: Literal["at_date", "when_online", "after_video_processing"]
    send_date: UnixTime | None = None
    repeat_period: int = Field(default=0, strict=True, ge=0, lt=2**31)

    @model_validator(mode="after")
    def check_state(self):
        if (self.send_date is None) != (self.kind == "when_online"):
            raise ValueError("Invalid scheduled send date")
        if self.kind != "at_date" and self.repeat_period != 0:
            raise ValueError("Invalid scheduled repeat period")
        return self


class ScheduledEditResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    operation_id: OperationId
    status: Literal["prepared", "rescheduled", "removed_from_queue", "unchanged", "conflict", "failed", "unknown"] = Field(
        description="removed_from_queue records acknowledgment and queue absence; delivery can race with removal.")
    action: Literal["reschedule", "cancel"]
    chat_id: ChatId
    chat_title: UntrustedText
    message_id: Id
    user_id: Id
    content_type: str = Field(max_length=80)
    text: UntrustedText
    original_schedule: _Schedule
    scheduled_at: UnixTime | None = Field(description="Requested send date as Unix seconds, or null for cancel.")
    observed_message_id: Id | None = Field(description="Latest observed queue ID, which can change after rescheduling.")
    observed_schedule: _Schedule | None
    observed_at: LocalTime | None
    created_at: LocalTime
    expires_at: LocalTime
    dispatched: bool = Field(strict=True)
    telegram_acknowledged: bool = Field(strict=True)
    error: str | None = Field(default=None, max_length=100)


class _Record(ScheduledEditResult):
    spec: PrepareScheduledEditRequest
    original_edit_date: int = Field(strict=True, ge=0, lt=2**31)
    identity: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_record(self):
        if (self.spec.operation_id, self.spec.chat_id, self.spec.message_id, self.spec.action) != (
            self.operation_id, self.chat_id, self.message_id, self.action
        ) or timestamp(self.spec.schedule_at) != self.scheduled_at:
            raise ValueError("Scheduled edit record does not match the prepared request")
        if (_server_id(self.message_id) is None or self.expires_at != self.created_at + PREVIEW_TTL
                or self.status in {"prepared", "unchanged", "conflict"} and self.dispatched
                or self.status in {"unknown", "rescheduled", "removed_from_queue"} and not self.dispatched
                or self.telegram_acknowledged and not self.dispatched
                or self.status == "removed_from_queue" and (not self.telegram_acknowledged or self.action != "cancel")
                or self.status in {"rescheduled", "unchanged"} and self.action != "reschedule"):
            raise ValueError("Invalid scheduled edit state")
        return self


def _server_id(message_id: int) -> int | None:
    # Pinned TDLib MessageId.h / MessageId.cpp. Low bits 100 select persistent
    # scheduled IDs (101/110 may be temporary). Only the high date bits change
    # after a reschedule. Never turn this component into an RPC argument.
    if not (type(message_id) is int and 2**21 < message_id < 2**51 and message_id & 7 == 4):
        return None
    return ((message_id >> 3) & ((1 << 18) - 1)) or None


def _queue(session: Any, chat_id: int) -> list[dict]:
    result = session.request({"@type": "getChatScheduledMessages", "chat_id": chat_id})
    if not isinstance(result, dict) or result.get("@type") != "messages":
        raise ValueError("Telegram did not provide the scheduled queue")
    rows = result.get("messages")
    total = result.get("total_count")
    if not isinstance(rows, list) or type(total) is not int or total != len(rows):
        raise ValueError("Telegram did not provide the complete scheduled queue")
    seen_ids, seen_server_ids = set(), set()
    for message in rows:
        if (not isinstance(message, dict) or message.get("@type") != "message"
                or type(message.get("chat_id")) is not int or message["chat_id"] != chat_id
                or type(message.get("id")) is not int or not 0 < message["id"] < 2**51
                or message["id"] & 7 not in {4, 5, 6} or message["id"] in seen_ids):
            raise ValueError("Invalid Telegram scheduled queue entry")
        seen_ids.add(message["id"])
        server_id = _server_id(message["id"])
        if server_id is not None:
            if server_id in seen_server_ids:
                raise ValueError("Ambiguous Telegram scheduled queue entry")
            seen_server_ids.add(server_id)
    return rows


def _schedule(message: dict) -> _Schedule:
    state = message.get("scheduling_state")
    if not isinstance(state, dict):
        raise ValueError("The exact message has no Telegram scheduling state")
    kind = state.get("@type")
    if kind == AT_DATE:
        date = state.get("send_date")
        if date != (message["id"] >> 21) + (1 << 30):
            raise ValueError("Scheduled send date does not match the native ID")
        return _Schedule(kind="at_date", send_date=date, repeat_period=state.get("repeat_period"))
    if kind == WHEN_ONLINE:
        return _Schedule(kind="when_online")
    if kind == AFTER_VIDEO:
        return _Schedule(kind="after_video_processing", send_date=state.get("send_date"))
    raise ValueError("Unknown Telegram scheduling state")


def _identity(message: dict) -> str:
    sender = message.get("sender_id")
    content = message.get("content")
    if (message.get("is_outgoing") is not True or message.get("sending_state") is not None
            or not isinstance(sender, dict) or not isinstance(content, dict)
            or not isinstance(content.get("@type"), str)):
        raise ValueError("Telegram did not provide an outgoing, server-scheduled message")
    return _digest({key: _stable(message.get(key))
                    for key in ("sender_id", "content", "media_album_id", "forward_info", "import_info",
                                "topic_id", "reply_to", "reply_markup")})


def _reschedule_blocker(rows: list[dict], message: dict, schedule: _Schedule) -> str | None:
    if schedule.kind == "after_video_processing" or schedule.repeat_period:
        return "Video-processing and repeating schedules cannot be moved by this operation"
    if (message.get("media_album_id") != "0" or message.get("forward_info") is not None
            or message.get("import_info") is not None):
        return "TDLib can reschedule an entire album or forward batch; select a standalone message"
    # Forwarding with hidden authors can omit forward_info. TDLib submits any
    # together-forwarded messages with the same original schedule date.
    if any(row["id"] != message["id"] and row["id"] >> 21 == message["id"] >> 21 for row in rows):
        return "Another queued message shares the original scheduling time"
    return None


def _permission(session: Any, request: PrepareScheduledEditRequest) -> bool:
    saved_messages = request.chat_id == session.user_id
    if request.action == "reschedule":
        field = "can_edit_scheduling_state"
    elif saved_messages:
        field = "can_be_deleted_only_for_self"
    else:
        field = "can_be_deleted_for_all_users"
    result = session.request({"@type": "getMessageProperties", "chat_id": request.chat_id,
                              "message_id": request.message_id})
    if not isinstance(result, dict) or result.get("@type") != "messageProperties":
        raise ValueError("Telegram did not provide scheduled message permissions")
    return result.get(field) is True


def _telegram_clock(session: Any) -> tuple[int, float]:
    started = time.monotonic()
    value = session.request({"@type": "getOption", "name": "unix_time"})
    if not isinstance(value, dict) or value.get("@type") != "optionValueInteger":
        raise ValueError("TDLib clock is unavailable")
    seconds = value.get("value")
    if not isinstance(seconds, str) or not seconds.isascii() or not seconds.isdecimal() or len(seconds) > 10:
        raise ValueError("TDLib clock is unavailable")
    if not 0 < int(seconds) < 2**31:
        raise ValueError("Invalid TDLib clock")
    return int(seconds), started


def _validate_dispatch_date(when: int, native_clock: tuple[int, float]) -> None:
    _validate_schedule(when)
    seconds, started = native_clock
    # TDLib silently interprets a date within ten seconds of its own clock
    # as send-now. Use the same one-minute minimum as ordinary scheduling,
    # including elapsed time spent in preflight and committing the journal.
    if when < seconds + (time.monotonic() - started) + 60:
        raise ValueError("Requested scheduling time is too close to the TDLib clock")


def _sending_enabled() -> bool:
    from .sending_settings import sending_enabled
    return sending_enabled()


class ScheduledMessageEdits:
    def __init__(self, directory: Path, user_id: int, *,
                 can_dispatch: Callable[[], bool] | None = None) -> None:
        if type(user_id) is not int or not 0 < user_id < 2**53:
            raise ValueError("Invalid Telegram account ID")
        ensure_private_dir(directory)
        self.directory = directory
        self.user_id = user_id
        self.can_dispatch = can_dispatch if can_dispatch is not None else _sending_enabled

    @contextmanager
    def _locked(self) -> Iterator[None]:
        fd = open_private_file(self.directory / ".scheduled-edits.lock")
        try:
            acquire_file_lock(fd, blocking=True)
            yield
        finally:
            os.close(fd)

    def _account(self, session: Any) -> None:
        if type(session.user_id) is not int or session.user_id != self.user_id:
            raise ValueError("Scheduled edit belongs to a different Telegram account")

    def _require_sending(self) -> None:
        if self.can_dispatch() is not True:
            raise ValueError("Sending is disabled. Enable it locally with `tgsearch sending on` first")

    def _path(self, operation_id: str) -> Path:
        request = ScheduledEditRequest(operation_id=operation_id)
        return self.directory / (request.operation_id + ".json")

    def _load(self, operation_id: str) -> _Record:
        path = self._path(operation_id)
        try:
            _assert_private_file(path)
        except FileNotFoundError:
            raise ValueError("Scheduled edit operation not found") from None
        if path.stat().st_size > MAX_RECORD_BYTES:
            raise ValueError("Invalid scheduled edit record")
        record = _Record.model_validate_json(path.read_bytes())
        if record.operation_id != operation_id or record.user_id != self.user_id:
            raise ValueError("Scheduled edit belongs to a different target or account")
        return record

    @staticmethod
    def _public(record: _Record) -> dict:
        return record.model_dump(mode="json", exclude={"spec", "original_edit_date", "identity"})

    def _save(self, record: _Record) -> dict:
        value = record.model_dump(mode="json")
        if len(record.model_dump_json().encode()) > MAX_RECORD_BYTES:
            raise ValueError("Scheduled edit record is too large")
        _atomic_private_json(self._path(record.operation_id), value)
        fsync_directory(self.directory)
        return self._public(record)

    def _expire(self, record: _Record) -> bool:
        if record.status == "prepared" and time.time() >= record.expires_at:
            record.status, record.error = "failed", "prepared_scheduled_edit_expired"
            self._save(record)
            return True
        return False

    def _guard_uncertain(self, request: PrepareScheduledEditRequest) -> None:
        # A new operation ID, including one for a date-changed TDLib ID of the
        # same scheduled server entry, must not bypass an uncertain dispatch.
        for path in self.directory.glob("*.json"):
            try:
                ScheduledEditRequest(operation_id=path.stem)
            except ValueError:
                continue
            if path.stem == request.operation_id:
                continue
            existing = self._load(path.stem)
            if (existing.status == "unknown" and existing.chat_id == request.chat_id
                    and _server_id(existing.message_id) == _server_id(request.message_id)):
                raise ValueError(f"Inspect existing operation_id {existing.operation_id} for this scheduled entry")

    def prepare(self, session: Any, *, operation_id: str, chat_id: int, message_id: int,
                action: Literal["reschedule", "cancel"], schedule_at: str | None = None) -> dict:
        request = PrepareScheduledEditRequest(operation_id=operation_id, chat_id=chat_id,
            message_id=message_id, action=action, schedule_at=schedule_at)
        self._account(session)
        with self._locked():
            try:
                self._path(operation_id).lstat()
            except FileNotFoundError:
                pass
            else:
                record = self._load(operation_id)
                if record.spec != request:
                    raise ValueError("operation_id already belongs to a different scheduled change")
                self._expire(record)
                return self._public(record)
            scheduled_at = timestamp(request.schedule_at)
            _validate_schedule(scheduled_at)
            chat = session.get_chat(chat_id)
            chat_type = chat.get("type") if isinstance(chat, dict) else None
            if (not isinstance(chat_type, dict) or chat.get("@type") != "chat"
                    or type(chat.get("id")) is not int or chat["id"] != chat_id
                    or chat_type.get("@type") not in {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}):
                raise ValueError("Telegram did not provide the exact cloud chat")
            rows = _queue(session, chat_id)
            message = next((row for row in rows if row["id"] == message_id), None)
            if message is None or _server_id(message_id) is None:
                raise ValueError("The exact message ID must be a server entry in the scheduled queue")
            self._guard_uncertain(request)
            original = _schedule(message)
            identity = _identity(message)
            if action == "reschedule":
                blocker = _reschedule_blocker(rows, message, original)
                if blocker:
                    raise ValueError(blocker)
            if not _permission(session, request):
                raise ValueError("Telegram does not permit this scheduled change")
            now = time.time()
            content = message["content"]
            formatted = content.get("text") or content.get("caption")
            preview = formatted.get("text", "") if isinstance(formatted, dict) else ""
            record = _Record(spec=request, operation_id=operation_id, status="prepared", action=action,
                chat_id=chat_id, chat_title=text(str(chat.get("title", "")), 256), message_id=message_id,
                user_id=self.user_id, content_type=content["@type"][:80], text=text(str(preview), 1000),
                original_schedule=original, scheduled_at=scheduled_at, original_edit_date=message.get("edit_date"),
                identity=identity, observed_message_id=message_id, observed_schedule=original, observed_at=now,
                created_at=now, expires_at=now + PREVIEW_TTL, dispatched=False, telegram_acknowledged=False)
            return self._save(record)

    def _matches_preview(self, record: _Record, rows: list[dict]) -> bool:
        message = next((row for row in rows if row["id"] == record.message_id), None)
        if message is None or _schedule(message) != record.original_schedule:
            return False
        if _identity(message) != record.identity or message.get("edit_date") != record.original_edit_date:
            return False
        return record.action == "cancel" or _reschedule_blocker(rows, message, record.original_schedule) is None

    def apply(self, session: Any, operation_id: str) -> dict:
        self._account(session)
        with self._locked():
            self._require_sending()
            record = self._load(operation_id)
            if record.status == "unknown":
                return self._reconcile(session, record)
            if record.status != "prepared" or self._expire(record):
                return self._public(record)
            self._guard_uncertain(record.spec)
            try:
                initial = _queue(session, record.chat_id)
                matches = self._matches_preview(record, initial)
                permitted = matches and _permission(session, record.spec)
                native_clock = None
                if permitted:
                    if record.scheduled_at is not None:
                        native_clock = _telegram_clock(session)
                    # Permission lookup can resolve an old date-encoded ID.
                    # Require exact membership again before writing the marker.
                    latest = _queue(session, record.chat_id)
                    matches = self._matches_preview(record, latest)
            except (TimeoutError, RuntimeError, ValueError):
                record.error = "scheduled_preflight_unavailable"
                return self._save(record)
            if not matches:
                record.status, record.error = "conflict", "scheduled_message_changed_since_prepare"
                return self._save(record)
            if not permitted:
                record.status, record.error = "failed", "scheduled_change_no_longer_permitted"
                return self._save(record)
            if self._expire(record):
                return self._public(record)
            if record.action == "reschedule":
                if record.scheduled_at is None or native_clock is None:
                    raise ValueError("The scheduled edit has no validated dispatch time")
                try:
                    _validate_dispatch_date(record.scheduled_at, native_clock)
                except ValueError:
                    record.status, record.error = "failed", "requested_schedule_no_longer_valid"
                    return self._save(record)
                if record.original_schedule.send_date == record.scheduled_at:
                    record.status, record.error = "unchanged", None
                    record.observed_at = time.time()
                    return self._save(record)
                payload = {"@type": "editMessageSchedulingState", "chat_id": record.chat_id,
                           "message_id": record.message_id, "scheduling_state": {
                               "@type": AT_DATE, "send_date": record.scheduled_at, "repeat_period": 0}}
            else:
                payload = {"@type": "deleteMessages", "chat_id": record.chat_id,
                           "message_ids": [record.message_id], "revoke": record.chat_id != self.user_id}
            self._require_sending()
            record.status, record.dispatched, record.error = "unknown", True, "native_result_unknown"
            record.observed_at = None
            record.observed_message_id = None
            record.observed_schedule = None
            self._save(record)
            if record.scheduled_at is not None and native_clock is not None:
                try:
                    _validate_dispatch_date(record.scheduled_at, native_clock)
                except ValueError:
                    record.status, record.dispatched = "failed", False
                    record.error = "requested_schedule_no_longer_valid"
                    return self._save(record)
            try:
                response = session.request(payload)
            except TdlibError as exc:
                if (400 <= exc.code < 500 and exc.code not in {408, 429}
                        and exc.message.strip().lower() not in {"request aborted", "request_aborted", "message_not_modified"}):
                    record.status, record.error = "failed", "telegram_refused_scheduled_change"
                    return self._save(record)
                return self._reconcile(session, record)
            except (RuntimeError, TimeoutError):
                return self._reconcile(session, record)
            if isinstance(response, dict) and response.get("@type") == "ok":
                record.telegram_acknowledged = True
                self._save(record)
            return self._reconcile(session, record)

    def _reconcile(self, session: Any, record: _Record) -> dict:
        server_id = _server_id(record.message_id)
        try:
            rows = _queue(session, record.chat_id)
            message = next((row for row in rows if _server_id(row["id"]) == server_id), None)
            schedule = _schedule(message) if message is not None else None
            same_entry = message is not None and _identity(message) == record.identity
        except (TimeoutError, RuntimeError, ValueError):
            record.error = "scheduled_readback_unavailable"
            return self._save(record)

        record.observed_at = time.time()
        record.observed_message_id = message["id"] if message is not None else None
        record.observed_schedule = schedule
        if record.action == "cancel":
            # TDLib removes queue entries optimistically while the RPC is in
            # flight. Absence without acknowledgment cannot establish removal.
            if message is None and record.telegram_acknowledged:
                record.status, record.error = "removed_from_queue", None
            else:
                record.error = "queue_removal_unconfirmed"
        elif (same_entry and schedule is not None and schedule.kind == "at_date"
              and schedule.send_date == record.scheduled_at and schedule.repeat_period == 0):
            record.status, record.error = "rescheduled", None
        else:
            record.error = "new_schedule_unconfirmed"
        return self._save(record)

    def status(self, session: Any, operation_id: str) -> dict:
        """Read an operation and reconcile uncertain dispatches using the queue."""
        self._account(session)
        with self._locked():
            record = self._load(operation_id)
            self._expire(record)
            if record.status == "unknown":
                return self._reconcile(session, record)
            return self._public(record)
