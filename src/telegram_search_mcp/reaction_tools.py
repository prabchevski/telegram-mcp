"""MCP tools for one exact-message checkmark."""
from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field

from .pinning import OperationId
from .reactions import ChatId, MessageId, ReactionResult

ReactionOperationId = Annotated[OperationId, Field(description=(
    "One UUID as 32 lowercase hex characters. After timeout or unknown, check status with the same ID. Never retry under a new ID."))]
ReactionChatId = Annotated[ChatId, Field(description="Exact native chat_id returned by Telegram MCP.")]
ReactionMessageId = Annotated[MessageId, Field(description="Exact native message_id within that chat_id.")]


def register(mcp, backend):
    @mcp.tool(title="Add or remove own ✅ on a Telegram message", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True))
    async def telegram_react_to_message(operation_id: ReactionOperationId, chat_id: ReactionChatId,
                                        message_id: ReactionMessageId,
                                        remove: Annotated[bool, Field(description=(
                                            "True removes this account's own ✅ from the message instead of adding it. "
                                            "Use only when the owner asks to remove that exact mark."))] = False
                                        ) -> ReactionResult:
        """Add a ✅ reaction to one exact message, or remove this account's own ✅.

        Does not send text. Removal leaves other reactions, including other people's, unchanged.
        """
        return ReactionResult.model_validate(await backend.react_to_message(
            operation_id=operation_id, chat_id=chat_id, message_id=message_id,
            **({"remove": True} if remove else {})))

    @mcp.tool(title="Check a Telegram reaction operation", annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True))
    async def telegram_get_reaction_status(operation_id: ReactionOperationId) -> ReactionResult:
        """Check the same reaction operation after timeout or uncertainty. Never reapplies it."""
        return ReactionResult.model_validate(await backend.get_reaction_status(operation_id=operation_id))
