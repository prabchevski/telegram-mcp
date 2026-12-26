"""Typed MCP endpoints. All native calls run on the existing serialized service."""
from __future__ import annotations

from typing import Annotated
from mcp.types import ToolAnnotations
from pydantic import Field

from . import checklists as lists
from . import file_speech as speech
from . import insights as data
from .navigation import ChatId, Id, Limit, TopicId
from .scheduled_edits import OperationId
from .workflow_tools import READ

Cursor = data.Cursor
EditIds = Annotated[list[lists.TaskId] | None, Field(max_length=30)]
NewTasks = Annotated[list[lists.Label] | None, Field(max_length=30)]


def register(mcp, backend, *, enable_sending):
    @mcp.tool(annotations=READ)
    async def telegram_get_message_engagement(chat_id: ChatId, message_id: Id,
            cursor: Cursor = None, limit: Limit = 20) -> data.EngagementResult:
        """Read a recent outgoing message's private read date or group viewers where available.
        Also return reaction totals and a page of visible senders. Null means unavailable, not unread.
        The cursor pages reaction senders. Viewer details are capped at 100.
        """
        return data.EngagementResult.model_validate(await backend.get_message_engagement(
            chat_id=chat_id, message_id=message_id, cursor=cursor, limit=limit))

    @mcp.tool(annotations=READ)
    async def telegram_list_saved_topics(cursor: Cursor = None, limit: Limit = 20) -> data.TopicPage:
        """List Saved Messages by source in Telegram order. Follow next_cursor for more sources."""
        return data.TopicPage.model_validate(await backend.list_saved_topics(cursor=cursor, limit=limit))

    @mcp.tool(annotations=READ)
    async def telegram_get_saved_topic_history(topic_id: ChatId, cursor: Cursor = None,
            limit: Limit = 20) -> data.Messages:
        """Read a Saved Messages source by topic_id from telegram_list_saved_topics, newest first."""
        return data.Messages.model_validate(await backend.get_saved_topic_history(
            topic_id=topic_id, cursor=cursor, limit=limit))

    @mcp.tool(annotations=READ)
    async def telegram_get_chat_event_log(chat_id: ChatId, query: Annotated[str, Field(max_length=200)] = "",
            user_ids: Annotated[list[Id] | None, Field(max_length=20)] = None,
            cursor: Cursor = None, limit: Limit = 20) -> data.EventPage:
        """Read the last 48 hours of admin events in a supergroup/channel you administer.
        Includes event types, actor IDs and selected changes, without copying deleted message bodies.
        """
        return data.EventPage.model_validate(await backend.get_chat_event_log(
            chat_id=chat_id, query=query, user_ids=user_ids or [], cursor=cursor, limit=limit))

    @mcp.tool(annotations=READ)
    async def telegram_get_chat_message_counts(chat_id: ChatId, topic_id: TopicId | None = None,
            local_only: bool = False) -> data.CountsResult:
        """Estimate file, photo, audio, link, poll and pin totals for a chat or forum topic.
        local_only requests cached counts. Null means unknown.
        """
        return data.CountsResult.model_validate(await backend.get_chat_message_counts(
            chat_id=chat_id, topic_id=topic_id, local_only=local_only))

    @mcp.tool(annotations=READ)
    async def telegram_get_newsfeed(from_read_position: bool = False, cursor: Cursor = None,
            limit: Limit = 20) -> data.Messages:
        """Read selected Telegram channels in feed order without marking them read.
        This may include channels hidden from chat lists. No recommendations or public search.
        """
        return data.Messages.model_validate(await backend.get_newsfeed(
            from_read_position=from_read_position, cursor=cursor, limit=limit))

    @mcp.tool(annotations=READ)
    async def telegram_get_speech_recognition_languages(chat_id: ChatId | None = None) -> speech.LanguageResult:
        """Get Telegram's likely voice languages for a cloud chat or this account, without transcribing."""
        return speech.LanguageResult.model_validate(await backend.get_speech_recognition_languages(chat_id=chat_id))

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                         idempotent_hint=False, open_world_hint=True))
    async def telegram_transcribe_file(file_path: Annotated[str, Field(max_length=4096)]) -> speech.Transcript:
        """Upload one explicitly owner-selected local OGG/Opus file up to 1 MB to Telegram for transcription.
        Requires an explicit request for this file, Premium or a trial. Never use for Secret Chats.
        May consume quota. Do not retry automatically. For a Telegram note use telegram_transcribe_voice.
        """
        return speech.Transcript.model_validate(await backend.transcribe_file(file_path=file_path))

    @mcp.tool(annotations=READ)
    async def telegram_get_checklist(chat_id: ChatId, message_id: Id) -> lists.Checklist:
        """Read an exact native checklist with task IDs, completion dates, actors and edit capabilities."""
        return lists.Checklist.model_validate(await backend.get_checklist(chat_id=chat_id, message_id=message_id))

    @mcp.tool(annotations=READ)
    async def telegram_get_checklist_edit_status(operation_id: OperationId) -> lists.EditResult:
        """Read the stored status for a checklist edit. Never dispatch or replace an uncertain change."""
        return lists.EditResult.model_validate(await backend.get_checklist_edit_status(operation_id=operation_id))

    if not enable_sending:
        return
    prepare = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                              open_world_hint=True)

    @mcp.tool(annotations=prepare)
    async def telegram_prepare_checklist(draft_id: OperationId, chat_id: ChatId, title: lists.Label,
            tasks: lists.Labels, others_can_add_tasks: bool = False,
            others_can_mark_tasks_as_done: bool = False) -> lists.Prepared:
        """Prepare a Premium checklist after an explicit request. Review the destination, tasks and rights.
        Use telegram_send_message once with this draft_id. Check telegram_get_send_status on uncertainty.
        """
        return lists.Prepared.model_validate(await backend.prepare_checklist(
            draft_id=draft_id, chat_id=chat_id, title=title, tasks=tasks,
            others_can_add_tasks=others_can_add_tasks, others_can_mark_tasks_as_done=others_can_mark_tasks_as_done))

    @mcp.tool(annotations=prepare)
    async def telegram_prepare_checklist_edit(operation_id: OperationId, chat_id: ChatId, message_id: Id,
            action: lists.Action, task_ids: EditIds = None, new_tasks: NewTasks = None) -> lists.EditResult:
        """Preview an explicit checklist change. Supply new_tasks for add or task_ids for complete/reopen.
        Select task IDs from telegram_get_checklist. Use a fresh 32-character lowercase hex operation ID.
        """
        return lists.EditResult.model_validate(await backend.prepare_checklist_edit(
            operation_id=operation_id, chat_id=chat_id, message_id=message_id, action=action,
            task_ids=task_ids or [], new_tasks=new_tasks or []))

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                         idempotent_hint=True, open_world_hint=True))
    async def telegram_apply_checklist_edit(operation_id: OperationId) -> lists.EditResult:
        """Apply the exact reviewed checklist change once within five minutes.
        For an uncertain result use telegram_get_checklist_edit_status and inspect the checklist.
        """
        return lists.EditResult.model_validate(await backend.apply_checklist_edit(operation_id=operation_id))
