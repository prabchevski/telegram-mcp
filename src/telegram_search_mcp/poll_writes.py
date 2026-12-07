"""Reviewed native poll creation and changes for the pinned TDLib runtime."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from .editing import _digest
from .models import OutgoingResult, OutputModel, TrustBoundary, UntrustedText
from .navigation import ChatId, Id, Request, text
from .paths import ensure_private_dir
from .platform_support import acquire_file_lock, fsync_directory, open_private_file
from .policy import _assert_private_file, _atomic_private_json
from .scheduled_edits import OperationId
from .tdjson import TdlibError


def _plain(value: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Poll text must be valid Unicode") from exc
    if any((ord(char) < 32 and char != "\n") or ord(char) == 127 for char in value):
        raise ValueError("Poll text contains unsupported control characters")
    return value


Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255), AfterValidator(_plain)]
Option = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100), AfterValidator(_plain)]
Options = Annotated[list[Option], Field(min_length=1, max_length=12)]
OptionId = Annotated[str, Field(min_length=1, max_length=128)]
Action = Literal["add_option", "remove_option", "close", "change_question", "replace_option", "change_settings"]
UNSUPPORTED_EDIT = "Telegram cannot rewrite the question, existing option text, or voting settings of a sent poll, even before anyone votes"
CLOSED_POLL = "Telegram cannot change options of a closed poll"
CANNOT_ADD = "Telegram only allows adding options to an eligible open-answer poll"
CANNOT_REMOVE = "Telegram only allows removing a dynamically added option with permission"
VOTES_NOT_ZERO = "Removal requires a visible zero vote count for this option"
CANNOT_CLOSE = "Telegram does not allow this account to close this poll"
ALREADY_CLOSED = "This poll is already closed"
DUPLICATE_OPTION = "The poll already contains that answer option"
MISSING_OPTION = "The selected option ID is not in this poll"
POLL_EDIT_ERRORS = (UNSUPPORTED_EDIT, CLOSED_POLL, CANNOT_ADD, CANNOT_REMOVE, VOTES_NOT_ZERO,
                    CANNOT_CLOSE, ALREADY_CLOSED, DUPLICATE_OPTION, MISSING_OPTION)
PREVIEW_TTL = 300
MAX_RECORD_BYTES = 64 * 1024


class PollDraft(Request):
    question: Question
    options: Options
    is_anonymous: bool = True
    allows_multiple_answers: bool = False
    allow_adding_options: bool = False

    @model_validator(mode="after")
    def check_options(self):
        if len({option.casefold() for option in self.options}) != len(self.options):
            raise ValueError("Poll options must be distinct")
        if self.is_anonymous and self.allow_adding_options:
            raise ValueError("Anonymous polls cannot accept additional options")
        return self


class PreparePollRequest(PollDraft):
    draft_id: OperationId
    chat_id: ChatId


class PreparedPollResult(OutgoingResult):
    poll: PollDraft


def _formatted(value: str) -> dict:
    return {"@type": "formattedText", "text": value, "entities": []}


def _input_option(value: str) -> dict:
    return {"@type": "inputPollOption", "text": _formatted(value), "media": None}


def poll_content(poll: PollDraft) -> dict:
    # Pinned TDLib initializes clear_draft=false for inputMessagePoll. Unlike
    # inputMessageText, this constructor has no clear_draft property.
    return {"@type": "inputMessagePoll", "question": _formatted(poll.question),
            "options": [_input_option(option) for option in poll.options],
            "description": None, "media": None, "is_anonymous": poll.is_anonymous,
            "allows_multiple_answers": poll.allows_multiple_answers, "allows_revoting": True,
            "members_only": False, "country_codes": [], "shuffle_options": False,
            "hide_results_until_closes": False,
            "type": {"@type": "inputPollTypeRegular", "allow_adding_options": poll.allow_adding_options},
            "open_period": 0, "close_date": 0, "is_closed": False}


def validate_poll_target(session, chat: dict, chat_id: int, poll: PollDraft) -> None:
    if chat.get("@type") != "chat" or type(chat.get("id")) is not int or chat["id"] != chat_id:
        raise ValueError("Telegram did not resolve the exact poll recipient")
    kind = chat.get("type") or {}
    if kind.get("@type") == "chatTypePrivate" and chat_id != session.user_id:
        user_id = kind.get("user_id")
        if type(user_id) is not int or user_id <= 0:
            raise ValueError("Telegram did not identify the private poll recipient")
        user = session.request({"@type": "getUser", "user_id": user_id})
        if user.get("id") != user_id or (user.get("type") or {}).get("@type") != "userTypeBot":
            raise ValueError("Private polls require a bot chat or Saved Messages")
    elif kind.get("@type") not in {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}:
        raise ValueError("Polls require an accessible non-secret cloud chat")
    if kind.get("is_channel") and not poll.is_anonymous:
        raise ValueError("Telegram channels require anonymous polls")


def prepare_poll(outbox, session, request: PreparePollRequest) -> dict:
    poll = PollDraft.model_validate(request.model_dump(exclude={"draft_id", "chat_id"}))
    result = outbox.prepare(session, draft_id=request.draft_id, recipient=str(request.chat_id),
                            text=poll.question, file_path=None, _poll=poll.model_dump())
    return PreparedPollResult(**result, poll=poll).model_dump(mode="json")


class PollEditRequest(Request):
    operation_id: OperationId


class PreparePollEditRequest(PollEditRequest):
    chat_id: ChatId
    message_id: Id
    action: Action
    option_text: Option | None = None
    option_id: OptionId | None = None

    @model_validator(mode="after")
    def check_action(self):
        if self.action not in {"add_option", "remove_option", "close"}:
            return self
        if (self.option_text is not None) != (self.action == "add_option"):
            raise ValueError("Only adding a poll option requires option_text")
        if (self.option_id is not None) != (self.action == "remove_option"):
            raise ValueError("Only removing a poll option requires its exact option_id")
        return self


class PollEditResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    operation_id: OperationId
    chat_id: ChatId
    chat_title: UntrustedText
    message_id: Id
    action: Literal["add_option", "remove_option", "close"]
    question: UntrustedText
    option_id: OptionId | None
    option_text: UntrustedText | None
    option_voter_count: int | None
    total_voter_count: int | None
    status: Literal["prepared", "applied", "conflict", "failed", "unknown"]
    detail: str = Field(max_length=256)


class _Record(PollEditResult):
    user_id: Id
    spec: PreparePollEditRequest
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_at: float = Field(ge=0, allow_inf_nan=False)


def _read_poll_for_edit(session, request: PreparePollEditRequest) -> tuple[dict, dict]:
    target = {"chat_id": request.chat_id, "message_id": request.message_id}
    message = session.request({"@type": "getMessage", **target})
    content = message.get("content") or {}
    if (message.get("@type") != "message" or message.get("chat_id") != request.chat_id
            or message.get("id") != request.message_id or content.get("@type") != "messagePoll"
            or message.get("sending_state") or message.get("scheduling_state") or message.get("forward_info")):
        raise ValueError("Select the original sent poll by its exact chat and message IDs")
    return content, target


def _revision(poll: dict) -> str:
    # New votes alone do not invalidate an add or close. A removal separately
    # requires a verified zero count on the option immediately before dispatch.
    return _digest({key: poll[key] for key in ("id", "question", "is_closed")} |
                   {"options": [(o["id"], o["text"]) for o in poll["options"]]})


def _review(session, request: PreparePollEditRequest, content: dict, target: dict) -> tuple[dict, dict | None]:
    poll = content["poll"]
    if poll["is_closed"]:
        raise ValueError(ALREADY_CLOSED if request.action == "close" else CLOSED_POLL)
    if request.action == "close":
        props = session.request({"@type": "getMessageProperties", **target})
        if props.get("can_be_edited") is not True:
            raise ValueError(CANNOT_CLOSE)
        return {"@type": "stopPoll", **target, "reply_markup": None}, None
    if request.action == "add_option":
        if content.get("can_add_option") is not True:
            raise ValueError(CANNOT_ADD)
        if any(o["text"]["text"].strip().casefold() == request.option_text.casefold() for o in poll["options"]):
            raise ValueError(DUPLICATE_OPTION)
        return {"@type": "addPollOption", **target, "option": _input_option(request.option_text)}, None

    option = next((o for o in poll["options"] if o["id"] == request.option_id), None)
    if option is None:
        raise ValueError(MISSING_OPTION)
    if not option.get("author"):
        raise ValueError(CANNOT_REMOVE)
    props = session.request({"@type": "getPollOptionProperties", **target, "poll_option_id": request.option_id})
    if props.get("can_be_deleted") is not True:
        raise ValueError(CANNOT_REMOVE)
    if poll.get("can_see_results") is not True or type(option.get("voter_count")) is not int or option["voter_count"] != 0:
        raise ValueError(VOTES_NOT_ZERO)
    return {"@type": "deletePollOption", **target, "option_id": request.option_id}, option


class PollEdits:
    def __init__(self, directory: Path, user_id: int, *, can_dispatch) -> None:
        ensure_private_dir(directory)
        self.directory = directory
        self.user_id = user_id
        self.can_dispatch = can_dispatch

    @contextmanager
    def _locked(self, session):
        if session.user_id != self.user_id:
            raise ValueError("Poll edit belongs to a different Telegram account")
        fd = open_private_file(self.directory / ".poll-edits.lock")
        try:
            acquire_file_lock(fd, blocking=True)
            yield
        finally:
            os.close(fd)

    def _path(self, operation_id: str) -> Path:
        request = PollEditRequest(operation_id=operation_id)
        return self.directory / (request.operation_id + ".json")

    def _load(self, operation_id: str) -> _Record:
        path = self._path(operation_id)
        try:
            _assert_private_file(path)
        except FileNotFoundError:
            raise ValueError("Poll edit operation not found") from None
        if path.stat().st_size > MAX_RECORD_BYTES:
            raise ValueError("Invalid poll edit record")
        record = _Record.model_validate_json(path.read_bytes())
        if (record.user_id != self.user_id or record.operation_id != operation_id
                or (record.chat_id, record.message_id, record.action) !=
                (record.spec.chat_id, record.spec.message_id, record.spec.action)
                or record.spec.operation_id != operation_id):
            raise ValueError("Poll edit belongs to a different target or account")
        return record

    @staticmethod
    def _public(record: _Record) -> dict:
        return record.model_dump(mode="json", exclude={"spec", "user_id", "revision", "expires_at"})

    def _save(self, record: _Record) -> dict:
        _atomic_private_json(self._path(record.operation_id), record.model_dump(mode="json"))
        fsync_directory(self.directory)
        return self._public(record)

    def _expire(self, record: _Record) -> None:
        if record.status == "prepared" and time.time() >= record.expires_at:
            record.status, record.detail = "failed", "Poll edit preview expired without dispatch"
            self._save(record)

    def prepare(self, session, request: PreparePollEditRequest) -> dict:
        if request.action not in {"add_option", "remove_option", "close"}:
            raise ValueError(UNSUPPORTED_EDIT)
        with self._locked(session):
            if self._path(request.operation_id).exists():
                previous = self._load(request.operation_id)
                if previous.spec != request:
                    raise ValueError("operation_id already belongs to a different poll edit")
                self._expire(previous)
                return self._public(previous)
            chat = session.get_chat(request.chat_id)
            if chat.get("@type") != "chat" or type(chat.get("id")) is not int or chat["id"] != request.chat_id:
                raise ValueError("Telegram did not resolve the exact poll chat")
            content, target = _read_poll_for_edit(session, request)
            _, option = _review(session, request, content, target)
            poll = content["poll"]
            label = option["text"]["text"] if option else request.option_text
            return self._save(_Record(
                **target, operation_id=request.operation_id, action=request.action, user_id=self.user_id,
                chat_title=text(chat["title"], 256), question=text(poll["question"]["text"]),
                option_id=request.option_id, option_text=text(label) if label else None,
                option_voter_count=option["voter_count"] if option else None,
                total_voter_count=poll["total_voter_count"] if poll.get("can_see_results") else None,
                status="prepared", detail="Prepared locally; the poll has not been changed",
                spec=request, revision=_revision(poll), expires_at=time.time() + PREVIEW_TTL,
            ))

    def apply(self, session, operation_id: str) -> dict:
        with self._locked(session):
            record = self._load(operation_id)
            self._expire(record)
            if record.status != "prepared":
                return self._public(record)
            try:
                content, target = _read_poll_for_edit(session, record.spec)
                if _revision(content["poll"]) != record.revision:
                    raise ValueError("The poll changed after the preview")
                payload, _ = _review(session, record.spec, content, target)
            except ValueError as exc:
                record.status = "conflict"
                record.detail = str(exc) if str(exc) in POLL_EDIT_ERRORS else "The selected poll changed after the preview"
                return self._save(record)
            self._expire(record)
            if record.status != "prepared":
                return self._public(record)
            if self.can_dispatch() is not True:
                raise ValueError("Sending is disabled. Enable it locally with `tgsearch sending on` first")
            record.status = "unknown"
            record.detail = "Telegram outcome unconfirmed; check this operation ID and never dispatch a replacement"
            self._save(record)
            try:
                response = session.request(payload)
                if response.get("@type") == "ok":
                    record.status, record.detail = "applied", "Telegram acknowledged the native poll change"
            except TdlibError as exc:
                if 400 <= exc.code < 500 and exc.code != 408:
                    record.status, record.detail = "failed", "Telegram rejected the native poll change"
            except (TimeoutError, RuntimeError):
                pass
            return self._save(record)

    def status(self, session, operation_id: str) -> dict:
        with self._locked(session):
            record = self._load(operation_id)
            self._expire(record)
            return self._public(record)
