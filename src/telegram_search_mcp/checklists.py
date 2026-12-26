"""Native checklists. New lists share the outbox. Edits are single-use, revision-bound."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .editing import _digest
from .insights import Exact, Result, exact, option, sender
from .models import OutgoingResult, OutputModel, UntrustedText
from .navigation import ChatId, Request, text
from .platform_support import acquire_file_lock, ensure_private_dir, fsync_directory, open_private_file
from .policy import _assert_private_file, _atomic_private_json
from .scheduled_edits import OperationId
from .tdjson import TdlibError

TaskId = Annotated[int, Field(strict=True, gt=0, lt=2**31)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255,
                                        pattern=r"^[^\x00-\x1f\x7f]+$")]
Labels = Annotated[list[Label], Field(min_length=1, max_length=30)]
Action = Literal["add", "complete", "reopen"]


class Task(OutputModel):
    task_id: TaskId
    label: UntrustedText
    completed_by: int | None
    completion_date: int


class Checklist(Result):
    chat_id: ChatId
    message_id: int
    title: UntrustedText
    tasks: list[Task]
    can_add: bool
    can_mark: bool


def read(session, request):
    _, msg, target = exact(session, request)
    if msg["content"]["@type"] != "messageChecklist":
        raise ValueError("Selected message is not a checklist")
    data = msg["content"]["list"]
    premium = session.request({"@type": "getMe"}).get("is_premium") is True
    tasks = [Task(task_id=row["id"], label=text(row["text"]["text"]),
                  completed_by=sender(row.get("completed_by")), completion_date=row["completion_date"])
             for row in data["tasks"]]
    return Checklist(**target, title=text(data["title"]["text"]), tasks=tasks,
                     can_add=premium and data["can_add_tasks"], can_mark=premium and data["can_mark_tasks_as_done"])


def _formatted(label):
    return {"@type": "formattedText", "text": label, "entities": []}


def _tasks(labels, start):
    return [{"@type": "inputChecklistTask", "id": number, "text": _formatted(label)}
            for number, label in enumerate(labels, start=start)]


def _limits(session, labels, existing=0):
    count = int(option(session, "checklist_task_count_max") or 0)
    length = int(option(session, "checklist_task_text_length_max") or 0)
    if existing + len(labels) > count or any(len(label) > length for label in labels):
        raise ValueError("Checklist exceeds Telegram task count or length limits")


class ChecklistDraft(Request):
    title: Label
    tasks: Labels
    others_can_add_tasks: bool = False
    others_can_mark_tasks_as_done: bool = False

    def check(self, session, chat, chat_id):
        kind = chat.get("type") or {}
        if (chat.get("id") != chat_id or kind.get("@type") not in
                {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}
                or kind.get("is_channel") or kind.get("is_direct_messages_group")):
            raise ValueError("Unsupported checklist destination")
        if kind["@type"] == "chatTypeSupergroup" and session.request({
                "@type": "getSupergroup", "supergroup_id": kind["supergroup_id"]}).get("is_direct_messages_group"):
            raise ValueError("Channel direct messages do not support checklists")
        if not session.request({"@type": "getMe"}).get("is_premium"):
            raise ValueError("Creating checklists requires Premium")
        if len(self.title) > int(option(session, "checklist_title_length_max") or 0):
            raise ValueError("Checklist title exceeds Telegram limit")
        _limits(session, self.tasks)

    def content(self):
        return {"@type": "inputMessageChecklist", "checklist": {
            "@type": "inputChecklist", "title": _formatted(self.title), "tasks": _tasks(self.tasks, 1),
            "others_can_add_tasks": self.others_can_add_tasks,
            "others_can_mark_tasks_as_done": self.others_can_mark_tasks_as_done}}


class Prepare(ChecklistDraft):
    draft_id: OperationId
    chat_id: ChatId


class Prepared(OutgoingResult):
    checklist: ChecklistDraft


def prepare(backend, session, req):
    outbox = backend._draft_outbox(session, req.draft_id, kind="checklist-outbox")
    draft = ChecklistDraft.model_validate(req.model_dump(exclude={"draft_id", "chat_id"}))
    result = outbox.prepare(session, draft_id=req.draft_id, recipient=str(req.chat_id),
                            text=req.title, file_path=None, _checklist=draft.model_dump())
    return Prepared(**result, checklist=draft)


class EditId(Request):
    operation_id: OperationId


class Change(Exact, EditId):
    action: Action
    task_ids: list[TaskId] = Field(default_factory=list, max_length=30)
    new_tasks: list[Label] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def consistent(self):
        if (bool(self.new_tasks) != (self.action == "add") or bool(self.task_ids) == bool(self.new_tasks)
                or len(set(self.task_ids)) != len(self.task_ids)):
            raise ValueError("Specify new_tasks for add, or unique task_ids for complete/reopen")
        return self


class EditResult(Result):
    change: Change
    before: Checklist
    status: Literal["prepared", "applied", "conflict", "expired", "unknown", "failed"]
    expires_at: int


class Record(EditResult):
    user_id: int


def _review(session, req):
    before = read(session, req)
    target = dict(chat_id=req.chat_id, message_id=req.message_id)
    properties = session.request({"@type": "getMessageProperties", **target})
    current = {task.task_id: task for task in before.tasks}
    if req.action == "add":
        if not before.can_add or not properties.get("can_add_tasks"):
            raise ValueError("Adding checklist tasks is not allowed")
        _limits(session, req.new_tasks, len(current))
        if max(current, default=0) + len(req.new_tasks) >= 2**31:
            raise ValueError("Task identifier overflow")
        return before, {"@type": "addChecklistTasks", **target,
                        "tasks": _tasks(req.new_tasks, max(current, default=0) + 1)}
    if not before.can_mark or not properties.get("can_mark_tasks_as_done"):
        raise ValueError("Changing checklist completion is not allowed")
    done = req.action == "complete"
    if any(i not in current or bool(current[i].completion_date) == done for i in req.task_ids):
        raise ValueError("Task missing or already in requested state")
    return before, {"@type": "markChecklistTasksAsDone", **target,
                    "marked_as_done_task_ids": req.task_ids if done else [],
                    "marked_as_not_done_task_ids": [] if done else req.task_ids}


def edit(session, operation, req, directory: Path, can_dispatch):
    ensure_private_dir(directory)
    path = directory / (req.operation_id + ".json")
    fd = open_private_file(directory / ".lock")
    try:
        acquire_file_lock(fd, blocking=True)
        if path.exists():
            _assert_private_file(path)
            if path.stat().st_size > 256 * 1024:
                raise ValueError("Invalid checklist record")
            record = Record.model_validate_json(path.read_bytes())
            if (record.user_id != session.user_id or record.change.operation_id != req.operation_id
                    or (isinstance(req, Change) and record.change != req)):
                raise ValueError("Operation already belongs to another checklist change")
        elif operation == "prepare_checklist_edit":
            before, _ = _review(session, req)
            record = Record(change=req, before=before, user_id=session.user_id,
                            expires_at=int(time.time()) + 300, status="prepared")
        else:
            raise ValueError("Unknown checklist change")

        def save():
            _atomic_private_json(path, record.model_dump(mode="json"))
            fsync_directory(directory)

        if record.status == "prepared" and time.time() >= record.expires_at:
            record.status = "expired"
        if record.status == "prepared" and operation == "apply_checklist_edit":
            try:
                current, payload = _review(session, record.change)
                if _digest(current.model_dump()) != _digest(record.before.model_dump()):
                    record.status = "conflict"
            except ValueError:
                record.status = "conflict"
            if time.time() >= record.expires_at:
                record.status = "expired"
            if record.status == "prepared":
                if not can_dispatch():
                    raise ValueError("Sending disabled")
                record.status = "unknown"
                save()
                try:
                    if session.request(payload).get("@type") == "ok":
                        record.status = "applied"
                except TdlibError as exc:
                    if 400 <= exc.code < 500 and exc.code != 408:
                        record.status = "failed"
                except (TimeoutError, RuntimeError):
                    pass
        if not path.exists() or operation == "apply_checklist_edit" or record.status == "expired":
            save()
        return EditResult.model_validate(record.model_dump(exclude={"user_id"}))
    finally:
        os.close(fd)
