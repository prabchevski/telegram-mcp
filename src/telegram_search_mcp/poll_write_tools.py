"""MCP tools for explicit, previewed poll writes."""
from mcp.types import ToolAnnotations

from .navigation import ChatId, Id
from .poll_writes import Action, Option, OptionId, Options, PollEditResult, PreparedPollResult, Question
from .scheduled_edits import OperationId


def register(mcp, backend, *, enable_sending=False):
    if not enable_sending:
        return

    preview = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

    @mcp.tool(title="Prepare a native Telegram poll for review", annotations=preview)
    async def telegram_prepare_poll(draft_id: OperationId, chat_id: ChatId, question: Question, options: Options,
                                    is_anonymous: bool = True, allows_multiple_answers: bool = False,
                                    allow_adding_options: bool = False) -> PreparedPollResult:
        """Prepare one ordinary poll for an exact native chat ID. This is a local preview.

        Generate one draft_id (32 lowercase hex characters) for this question, options,
        settings and chat. Review the preview before calling telegram_send_message
        with that same draft_id. Use telegram_get_send_status with that ID after an
        unknown outcome. Never send a replacement draft to resolve an unknown outcome.
        Open answers require a non-anonymous poll outside broadcast channels.
        """
        return PreparedPollResult.model_validate(await backend.prepare_poll(
            draft_id=draft_id, chat_id=chat_id, question=question, options=options,
            is_anonymous=is_anonymous, allows_multiple_answers=allows_multiple_answers,
            allow_adding_options=allow_adding_options))

    @mcp.tool(title="Preview a native Telegram poll edit", annotations=preview)
    async def telegram_prepare_poll_edit(operation_id: OperationId, chat_id: ChatId, message_id: Id, action: Action,
                                         option_text: Option | None = None, option_id: OptionId | None = None) -> PollEditResult:
        """Preview an explicit add_option, remove_option or close on a sent poll.

        Use the exact native chat and message IDs. For add_option, supply option_text.
        For remove_option, use an exact opaque option_id from telegram_get_poll.
        Removal requires a dynamically added option with a visible zero vote count.
        Telegram cannot rewrite a sent poll's question, option text or voting settings.
        Review the result and use the same operation_id with telegram_apply_poll_edit.
        """
        return PollEditResult.model_validate(await backend.prepare_poll_edit(
            operation_id=operation_id, chat_id=chat_id, message_id=message_id, action=action,
            option_text=option_text, option_id=option_id))

    @mcp.tool(title="Apply a reviewed Telegram poll edit", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True))
    async def telegram_apply_poll_edit(operation_id: OperationId) -> PollEditResult:
        """Apply one reviewed poll edit under its original operation ID.

        Rechecks the target and restrictions. Telegram has no atomic check-and-delete;
        a vote on the option can arrive after a visible zero is checked. On timeout
        use telegram_get_poll_edit_status with the same operation ID; do not retry
        under a new ID.
        """
        return PollEditResult.model_validate(await backend.apply_poll_edit(operation_id=operation_id))

    @mcp.tool(title="Read a prepared Telegram poll edit status", annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False))
    async def telegram_get_poll_edit_status(operation_id: OperationId) -> PollEditResult:
        """Read the recorded outcome for the same edit operation. Never applies it."""
        return PollEditResult.model_validate(await backend.get_poll_edit_status(operation_id=operation_id))
