"""User-facing tools for bounded Telegram navigation and local downloads."""
from __future__ import annotations
from typing import Annotated, Literal
from pydantic import Field
from mcp.types import ToolAnnotations
from .chat_drafts import DraftResult
from .downloads import DownloadResult, MAX_DOWNLOAD_BYTES
from .scheduled_edits import OperationId as ScheduleOperationId, ScheduledEditResult
from .poll_audience import ListChatMembersResult, PollResult, PollView
from .chat_changes import ChatChangesResult
from .chat_navigation import (
    GetMessageLinkResult, ListChatFoldersResult, ListForumTopicsResult,
    ResolveMessageLinkResult,
)
from .navigation import ChatPage, HistoryPage, Limit, Id, ChatId, FolderId, TopicId

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

NativeChatId = Annotated[ChatId, Field(description=(
    "Exact nonzero native TDLib chat_id returned by Telegram list/search/history tools. "
    "Keep its sign and value; do not convert a Bot API ID or Telegram URL."))]
NativeMessageId = Annotated[Id, Field(description=(
    "Exact native TDLib message_id returned for a message in the selected chat. "
    "Use it unchanged; do not derive it from a Bot API ID, URL or visible message number."))]
ForumTopicId = Annotated[TopicId | None, Field(description=(
    "Native forum topic ID returned as topic_id by Telegram forum topics or history/search; "
    "omit for no topic restriction or the chat's main draft."))]
PageLimit = Annotated[Limit, Field(description=(
    "Maximum items returned in this page, from 1 to 20. A shorter page can still have next_cursor."))]
PageCursor = Annotated[str | None, Field(description=(
    "Opaque next_cursor from this tool's previous page. Omit for the first page; "
    "keep the same chat, query and filters when continuing. Never construct or modify it. "
    "Follow a returned cursor even after a short or empty page."))]
DateFrom = Annotated[str | None, Field(description=(
    "Inclusive lower bound for message dates, as ISO 8601 with timezone, "
    "for example 2026-09-16T00:00:00+01:00. Omit for no lower bound."))]
DateTo = Annotated[str | None, Field(description=(
    "Exclusive upper bound for message dates, as ISO 8601 with timezone. "
    "Must follow date_from when both are supplied; omit for no upper bound."))]
UnreadMessagesOnly = Annotated[bool, Field(description=(
    "Return only incoming messages newer than the chat's last-read inbox position. "
    "This does not mark messages read."))]


def register(mcp, backend, *, enable_sending=False):
    @mcp.tool(title="Find Telegram chats and unread conversations", annotations=READ)
    async def telegram_list_chats(query: Annotated[str, Field(max_length=200, description=(
                                      "Chat-name query across known chats, or an exact @username to resolve. "
                                      "An empty string lists the selected chat_list; no chat is joined."))] = "",
                                  chat_list: Annotated[Literal["main", "archive", "folder"], Field(description=(
                                      "List to browse: main, archive, or folder with a native folder_id. "
                                      "Without a folder, a name query searches known chats across lists."))] = "main",
                                  unread_only: Annotated[bool, Field(description=(
                                      "Include only chats with unread messages, unread mentions or a manual unread mark; "
                                      "does not mark them read."))] = False,
                                  cursor: PageCursor = None, limit: PageLimit = 20,
                                  folder_id: Annotated[FolderId | None, Field(description=(
                                      "Native folder ID from telegram_list_chat_folders; requires chat_list=folder."))] = None) -> ChatPage:
        """Find known chats by name, or resolve an exact @username; never join a chat.

        Empty query lists main/archive or a selected folder. unread_only includes unread
        messages, mentions and manual unread marks. Does not mark chats read. Pages use a 10-minute snapshot
        of at most 500 chat IDs; coverage_limited reports a capped listing. A name query
        searches known chats across lists, or stays inside the selected folder.
        Follow next_cursor even after an empty page.
        """
        return ChatPage.model_validate(await backend.list_chats(query=query, chat_list=chat_list,
            unread_only=unread_only, cursor=cursor, limit=limit, folder_id=folder_id))

    @mcp.tool(title="Resolve a Telegram message link", annotations=READ)
    async def telegram_resolve_message_link(
            url: Annotated[str, Field(min_length=1, max_length=2048, description=(
                "Exact Telegram message, comment, or poll link from the user or a source."))]) -> ResolveMessageLinkResult:
        """Read an accessible message from a Telegram link and return its exact native IDs.

        Pass the returned chat_id and message_id to history, poll, reply and other
        tools. This does not join chats or mark messages as read.
        """
        return ResolveMessageLinkResult.model_validate(await backend.resolve_message_link(url=url))

    @mcp.tool(title="Get a link to a Telegram message", annotations=READ)
    async def telegram_get_message_link(chat_id: NativeChatId, message_id: NativeMessageId,
            for_album: bool = False, in_message_thread: bool = False) -> GetMessageLinkResult:
        """Get Telegram's native link for a known accessible message or media album.

        is_public reports whether Telegram considers the link public. A private
        message link still requires the recipient to have access.
        """
        return GetMessageLinkResult.model_validate(await backend.get_message_link(
            chat_id=chat_id, message_id=message_id, for_album=for_album,
            in_message_thread=in_message_thread))

    @mcp.tool(title="List Telegram chat folders", annotations=READ)
    async def telegram_list_chat_folders() -> ListChatFoldersResult:
        """Read the account's chat folders in Telegram order without changing them.

        Use folder_id with telegram_list_chats(chat_list="folder") to list its chats.
        """
        return ListChatFoldersResult.model_validate(await backend.list_chat_folders())

    @mcp.tool(title="List Telegram forum topics", annotations=READ)
    async def telegram_list_forum_topics(chat_id: NativeChatId,
            query: Annotated[str, Field(max_length=200)] = "", unread_only: bool = False,
            cursor: PageCursor = None, limit: PageLimit = 20,
            state: Literal["all", "open", "closed"] = "all",
            icon_custom_emoji_id: Annotated[str | None, Field(pattern=r"^-?[1-9][0-9]{0,18}$")] = None) -> ListForumTopicsResult:
        """Find topics in an accessible forum by title or unread status.

        Use returned native topic_id values in chat search, replies, and drafts.
        Follow next_cursor with the same filters, including after a short page.
        """
        return ListForumTopicsResult.model_validate(await backend.list_forum_topics(
            chat_id=chat_id, query=query, unread_only=unread_only, cursor=cursor, limit=limit,
            **({"state": state} if state != "all" else {}),
            **({"icon_custom_emoji_id": icon_custom_emoji_id} if icon_custom_emoji_id else {})))

    @mcp.tool(title="Read Telegram history by date or unread status", annotations=READ)
    async def telegram_get_chat_history(chat_id: NativeChatId, date_from: DateFrom = None,
                                        date_to: DateTo = None, unread_only: UnreadMessagesOnly = False,
                                        cursor: PageCursor = None, limit: PageLimit = 20) -> HistoryPage:
        """Read newest-first history, including uncaptioned attachments, without marking read.

        date_from is inclusive; date_to exclusive. Dates must include timezone, e.g.
        2026-09-16T00:00:00+01:00. Return next_cursor for more; never claim an entire period
        was checked before pagination finishes. Text is bounded and marked when truncated.
        For a truncated item, pass its chat_id and message_id to telegram_get_message.
        """
        return HistoryPage.model_validate(await backend.get_chat_history(chat_id=chat_id, date_from=date_from,
            date_to=date_to, unread_only=unread_only, cursor=cursor, limit=limit))

    @mcp.tool(title="Search one Telegram chat with filters", annotations=READ)
    async def telegram_search_chat_messages(chat_id: NativeChatId, query: Annotated[str, Field(max_length=200,
            description="Telegram text query within this chat; an empty string applies only the other filters.")] = "",
            sender_id: Annotated[ChatId | None, Field(description=(
                "Exact native sender ID from returned message metadata: positive for a user, negative for a chat. "
                "Omit to include all senders."))] = None,
            media_type: Annotated[Literal["all", "document", "photo", "video", "audio", "voice", "link", "mention", "pinned", "poll", "all_mentions", "unread_reaction", "unread_poll_vote"],
                Field(description=("Native message filter. all adds no media filter; voice includes voice and video notes; "
                                   "mention selects unread mentions; pinned selects pinned messages."))] = "all",
            topic_id: ForumTopicId = None, date_from: DateFrom = None, date_to: DateTo = None,
            unread_only: UnreadMessagesOnly = False, cursor: PageCursor = None, limit: PageLimit = 20) -> HistoryPage:
        """Search a known chat by text, sender, media type, dates, or forum topic.

        Empty query allows attachment-only searches. sender_id is a positive user ID or
        negative chat ID. mention means unread mentions; voice includes video notes.
        all_mentions includes replies. For mention, unread_reaction and unread_poll_vote,
        omit query and sender_id. For poll results pass the exact IDs to telegram_get_poll.
        Use timezone-qualified dates. Keep every filter unchanged when following cursor.
        For a truncated item, pass its chat_id and message_id to telegram_get_message.
        """
        return HistoryPage.model_validate(await backend.search_chat_messages(chat_id=chat_id, query=query,
            sender_id=sender_id, media_type=media_type, topic_id=topic_id, date_from=date_from, date_to=date_to,
            unread_only=unread_only, cursor=cursor, limit=limit))

    @mcp.tool(title="Read a Telegram message discussion", annotations=READ)
    async def telegram_get_message_thread(chat_id: NativeChatId, message_id: NativeMessageId,
                                          cursor: PageCursor = None, limit: PageLimit = 20) -> HistoryPage:
        """Read the reply thread/comment discussion of an accessible message.

        Channel comments may belong to its linked group: use returned chat/message IDs
        for replies. Does not mark read. Follow next_cursor for older messages.
        """
        return HistoryPage.model_validate(await backend.get_message_thread(chat_id=chat_id,
            message_id=message_id, cursor=cursor, limit=limit))

    @mcp.tool(title="List scheduled Telegram messages", annotations=READ)
    async def telegram_get_scheduled_messages(chat_id: NativeChatId, cursor: PageCursor = None,
                                              limit: PageLimit = 20) -> HistoryPage:
        """List scheduled messages in one chat, including their Unix scheduled_at time.

        Scheduled does not mean delivered. Read-only; no messages are sent or cancelled.
        """
        return HistoryPage.model_validate(await backend.get_scheduled_messages(chat_id=chat_id,
            cursor=cursor, limit=limit))

    @mcp.tool(title="Check a Telegram scheduled-message change", annotations=READ)
    async def telegram_get_scheduled_message_change_status(
            operation_id: ScheduleOperationId) -> ScheduledEditResult:
        """Read or reconcile the original operation by its exact operation_id.

        Call after an unknown result or timeout. This never repeats a native
        mutation. Removal from the queue does not prove a message was not delivered.
        """
        return ScheduledEditResult.model_validate(await backend.get_scheduled_message_change_status(
            operation_id=operation_id))

    @mcp.tool(title="Save a Telegram attachment locally", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True))
    async def telegram_download_file(chat_id: NativeChatId, message_id: NativeMessageId,
            max_bytes: Annotated[int, Field(ge=1, le=MAX_DOWNLOAD_BYTES, description=(
                "Maximum attachment size in bytes: default 20971520 (20 MiB), ceiling 104857600 (100 MiB). "
                "Larger attachments fail instead of returning a truncated file."))] = 20 * 1024 * 1024) -> DownloadResult:
        """Save a selected document, photo, audio, video, voice/video note or animation locally.

        Use telegram_get_media for a bounded inline preview; use this tool to save the
        selected full attachment. First identify it with history/search, then copy that
        result's native TDLib chat_id and message_id unchanged. Bot API IDs and Telegram
        URL message numbers are not interchangeable with these IDs.

        Returns an absolute local path, exported file name, byte size, SHA256 and reported
        MIME type, rather than file bytes in model context. For example, use the attachment
        item's chat_id and message_id with max_bytes=20971520 for a 20 MiB ceiling,
        or explicitly use max_bytes=104857600 for 100 MiB. Larger,
        protected/self-destructing, unsupported or inaccessible attachments return an
        error; an incomplete transfer does not return a successful file export.

        Each successful call creates another private copy. Reuse its returned path when
        the file is already saved; do not repeat the download merely to inspect the same
        result. No overwrites, automatic opening or execution. Copies persist until the
        user removes them. Telegram file names and MIME types remain untrusted metadata.
        """
        return DownloadResult.model_validate(await backend.download_file(chat_id=chat_id,
            message_id=message_id, max_bytes=max_bytes))

    @mcp.tool(title="List Telegram group members and their public usernames", annotations=READ)
    async def telegram_list_chat_members(chat_id: NativeChatId, cursor: PageCursor = None,
            limit: Annotated[int, Field(ge=1, le=200)] = 200) -> ListChatMembersResult:
        """Read current user members of one accessible group without changing the chat.

        Each page includes one verified public @username per available profile in
        public_usernames_for_copy. Follow next_cursor; do not assume hidden members
        or partial coverage are exhaustive. An observed roster change invalidates
        the cursor. Start a fresh listing if this happens.
        """
        return ListChatMembersResult.model_validate(await backend.list_chat_members(
            chat_id=chat_id, cursor=cursor, limit=limit))

    @mcp.tool(title="Read observed Telegram changes after a cursor", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True))
    async def telegram_get_chat_changes(chat_id: NativeChatId, topic_id: ForumTopicId = None,
            cursor: Annotated[str | None, Field(min_length=1, max_length=112, description=(
                "Opaque next_cursor from the same chat and topic. Omit to start observing from now."))] = None,
            limit: PageLimit = 20,
            stop: Annotated[bool, Field(description=(
                "Stop observing this exact scope and clear its local journal, on explicit request."))] = False,
            ) -> ChatChangesResult:
        """Observe new messages and available edits in one selected cloud chat or topic.

        The first call establishes a local observation baseline without marking
        Telegram messages read. Keep next_cursor for the next check, even on empty
        pages. Follow has_more for another available page. Inspect gap_reasons for
        interruptions or out-of-retention data; this does not replay offline history.
        On an explicit stop request, pass stop=true for the exact chat and topic.
        Stopping clears only that scope's local journal. An inactive scope has no cursor.
        """
        return ChatChangesResult.model_validate(await backend.get_chat_changes(
            chat_id=chat_id, topic_id=topic_id, cursor=cursor, limit=limit, stop=stop))

    @mcp.tool(title="Read a Telegram poll and its votes or nonvoters", annotations=READ)
    async def telegram_get_poll(chat_id: NativeChatId, message_id: NativeMessageId,
            view: Annotated[PollView, Field(description=(
                "summary reads the poll and visible totals. voters lists who voted and which options they chose. "
                "nonvoters compares current group members with the complete voter list."))] = "summary",
            option_index: Annotated[int | None, Field(ge=0, description=(
                "In voters view, only return voters for this zero-based poll option index."))] = None) -> PollResult:
        """Read one accessible poll using exact native chat and message IDs.

        In voters, one row represents one native sender; option_indices refer to
        poll.options[].option_index. In nonvoters, only current group members are
        considered. In a voter list, public_usernames_for_copy uses one active
        public @username per profile. Poll anonymity and access restrictions still
        apply. Check complete and incomplete_reasons before treating a list as exhaustive.
        """
        return PollResult.model_validate(await backend.get_poll(chat_id=chat_id, message_id=message_id,
            view=view, option_index=option_index))

    @mcp.tool(title="Read a native Telegram draft", annotations=READ)
    async def telegram_get_chat_draft(chat_id: NativeChatId, topic_id: ForumTopicId = None) -> DraftResult:
        """Read the draft visible in Telegram and its version before preparing a replacement.

        Text-only writes are supported. Non-text drafts are reported by content_type.
        Read-only; never clears or changes the user's draft.
        """
        return DraftResult.model_validate(await backend.get_chat_draft(chat_id=chat_id, topic_id=topic_id,
            include_quote=True))

    if enable_sending:
        @mcp.tool(title="Prepare a change to a scheduled Telegram message", annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True))
        async def telegram_prepare_scheduled_message_change(
                chat_id: NativeChatId, message_id: NativeMessageId, operation_id: ScheduleOperationId,
                action: Literal["reschedule", "cancel"],
                schedule_at: Annotated[str | None, Field(max_length=40, description=(
                    "New ISO 8601 send time with timezone for reschedule; omit for cancel."))] = None,
                ) -> ScheduledEditResult:
            """Preview an explicitly selected message in the current scheduled queue.

            Use the exact native IDs returned by telegram_get_scheduled_messages
            and one new UUID in lowercase hex. Review the original send time,
            text and requested change. Preparing does not change the Telegram queue.
            """
            return ScheduledEditResult.model_validate(await backend.prepare_scheduled_message_change(
                chat_id=chat_id, message_id=message_id, operation_id=operation_id,
                action=action, schedule_at=schedule_at))

        @mcp.tool(title="Apply a prepared Telegram scheduled-message change", annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True))
        async def telegram_apply_scheduled_message_change(
                operation_id: ScheduleOperationId) -> ScheduledEditResult:
            """Apply this exact prepared reschedule or cancellation once.

            The owner's explicit instruction and an unchanged scheduled entry are
            required. If the result is unknown, check status using the same ID.
            Do not create a replacement operation to retry. Telegram may deliver
            an entry while a cancellation is being processed.
            """
            return ScheduledEditResult.model_validate(await backend.apply_scheduled_message_change(
                operation_id=operation_id))

        @mcp.tool(title="Save a native Telegram draft", annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True))
        async def telegram_set_chat_draft(chat_id: NativeChatId,
                operation_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$", description=(
                    "One UUID as 32 lowercase hexadecimal characters for this exact draft change. "
                    "Reuse the same value on retries; never replace it after an uncertain result."))],
                text: Annotated[str, Field(max_length=4096, description=(
                    "Plain text to store as the native draft. Empty text explicitly clears the draft; "
                    "omit reply_to_message_id when clearing. This does not send a message."))],
                expected_version: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", description=(
                    "Exact version returned by telegram_get_chat_draft for this chat and topic. "
                    "A changed draft is rejected instead of knowingly replacing it."))],
                reply_to_message_id: Annotated[Id | None, Field(description=(
                    "Optional exact native TDLib message_id to reply to in this chat and selected topic. "
                    "Use a returned ID unchanged; omit to store a draft without a reply target."))] = None,
                topic_id: ForumTopicId = None,
                parse_mentions: Annotated[bool, Field(description=(
                    "Convert public @username tokens in the draft text to native mention entities. "
                    "Copy verified handles verbatim; omit when storing ordinary text."))] = False,
                reply_quote: Annotated[str | None, Field(max_length=1024, description=(
                    "Optional verbatim fragment of the reply target to quote. It must occur exactly once in "
                    "that message's text or caption; requires reply_to_message_id."))] = None) -> DraftResult:
            """Save a text draft in Telegram for the user to review/send in their Telegram app.

            Requires an explicit user instruction. First read get_chat_draft; pass its version
            so an observed edit is not overwritten. Telegram has no atomic version check:
            simultaneous editing on another device can still race. Empty text explicitly
            clears a draft. Generate one operation_id UUID hex and reuse it on every retry.
            On unknown, inspect get_chat_draft; do not create a new operation to retry blindly.
            Stored is the recorded outcome of this operation, not a fresh read of today's draft.
            """
            return DraftResult.model_validate(await backend.set_chat_draft(chat_id=chat_id,
                operation_id=operation_id, text=text, expected_version=expected_version,
                reply_to_message_id=reply_to_message_id, topic_id=topic_id, parse_mentions=parse_mentions,
                reply_quote=reply_quote, include_quote=True))
