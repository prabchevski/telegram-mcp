"""One exact-message checkmark, with durable at-most-once native dispatch."""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Annotated, Literal

from pydantic import Field

from .models import OutputModel
from .navigation import ChatId, Id as MessageId, Request
from .paths import ensure_private_dir
from .pinning import OperationId
from .platform_support import fsync_directory
from .policy import _assert_private_file, _atomic_private_json
from .tdjson import TdlibError

CHECKMARK = "✅"
CustomEmojiId = Annotated[str, Field(strict=True, pattern=r"^[1-9][0-9]{0,18}$")]


class ReactionStatusRequest(Request):
    operation_id: OperationId


class ReactionRequest(ReactionStatusRequest):
    chat_id: ChatId
    message_id: MessageId
    remove: bool = False


class ReactionResult(ReactionRequest, OutputModel):
    user_id: MessageId
    reaction: Literal["✅"] = CHECKMARK
    status: Literal["reacted", "removed", "unchanged", "failed", "unknown"] = "unknown"
    dispatched: bool = False
    telegram_acknowledged: bool = False
    custom_emoji_id: CustomEmojiId | None = None
    observed_chosen: bool | None = None
    error: str | None = None

    def payload(self) -> dict:
        if self.custom_emoji_id is not None:
            return {"@type": "reactionTypeCustomEmoji", "custom_emoji_id": self.custom_emoji_id}
        return {"@type": "reactionTypeEmoji", "emoji": CHECKMARK}


def custom_id(value: object) -> str | None:
    # TDLib JSON emits signed int64 fields as strings.
    if (isinstance(value, str) and 0 < len(value) <= 19 and value.isascii()
            and value.isdecimal() and not value.startswith("0") and int(value) < 2**63):
        return value
    return None


def checkmarks(response: dict) -> list[str]:
    if not isinstance(response, dict) or response.get("@type") != "stickers" or not isinstance(response.get("stickers"), list):
        raise ValueError("Invalid Telegram custom emoji list")
    result = []
    for sticker in response["stickers"]:
        if not isinstance(sticker, dict):
            continue
        full_type = sticker.get("full_type") or {}
        if (sticker.get("@type") == "sticker" and sticker.get("emoji") == CHECKMARK
                and isinstance(full_type, dict) and full_type.get("@type") == "stickerFullTypeCustomEmoji"):
            identifier = custom_id(full_type.get("custom_emoji_id"))
            if identifier is not None:
                result.append(identifier)
    return result


def lookup_checkmarks(session, ids: list[str]) -> set[str]:
    found = set()
    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]
        response = session.request({"@type": "getCustomEmojiStickers", "custom_emoji_ids": batch})
        found.update(set(checkmarks(response)).intersection(batch))
    return found


def chosen_reactions(session, target: dict) -> list[dict]:
    message = session.request({"@type": "getMessage", **target})
    if (not isinstance(message, dict) or message.get("@type") != "message" or type(message.get("id")) is not int
            or message["id"] != target["message_id"] or type(message.get("chat_id")) is not int
            or message["chat_id"] != target["chat_id"]
            or any(message.get(field) is not None for field in
                   ("sending_state", "scheduling_state", "self_destruct_type", "ephemeral_content", "receiver_id"))
            or message.get("self_destruct_in", 0) != 0):
        raise ValueError("Telegram did not provide the exact eligible message")
    interactions = message.get("interaction_info")
    if interactions is None:
        return []
    if not isinstance(interactions, dict) or interactions.get("@type") != "messageInteractionInfo":
        raise ValueError("Invalid Telegram interaction state")
    reactions = interactions.get("reactions")
    if reactions is None:
        return []
    if (not isinstance(reactions, dict) or reactions.get("@type") != "messageReactions"
            or not isinstance(reactions.get("reactions"), list)):
        raise ValueError("Invalid Telegram reaction state")
    chosen = []
    for item in reactions["reactions"]:
        if (not isinstance(item, dict) or item.get("@type") != "messageReaction"
                or type(item.get("is_chosen")) is not bool or not isinstance(item.get("type"), dict)):
            raise ValueError("Invalid Telegram reaction state")
        if item["is_chosen"]:
            chosen.append(item["type"])
    return chosen


def available_checkmark(session, target: dict) -> tuple[bool, str | None]:
    result = session.request({"@type": "getMessageAvailableReactions", **target, "row_size": 8})
    if (not isinstance(result, dict) or result.get("@type") != "availableReactions"
            or result.get("unavailability_reason") is not None):
        return False, None
    ids = []
    for group in ("top_reactions", "recent_reactions", "popular_reactions"):
        if not isinstance(result.get(group), list):
            raise ValueError("Invalid Telegram available reactions")
        for item in result[group]:
            if (not isinstance(item, dict) or item.get("@type") != "availableReaction"
                    or item.get("needs_premium") is not False or not isinstance(item.get("type"), dict)):
                continue
            reaction = item["type"]
            if reaction == {"@type": "reactionTypeEmoji", "emoji": CHECKMARK}:
                return True, None
            if reaction.get("@type") == "reactionTypeCustomEmoji":
                identifier = custom_id(reaction.get("custom_emoji_id"))
                if identifier is not None and identifier not in ids:
                    ids.append(identifier)
    matches = lookup_checkmarks(session, ids)
    for identifier in ids:
        if identifier in matches:
            return True, identifier
    if result.get("allow_custom_emoji") is True:
        premium = session.request({"@type": "getOption", "name": "is_premium"})
        if premium.get("@type") == "optionValueBoolean" and premium.get("value") is True:
            stickers = session.request({"@type": "searchStickers", "sticker_type": {"@type": "stickerTypeCustomEmoji"},
                                        "emojis": CHECKMARK, "query": "", "input_language_codes": [],
                                        "offset": 0, "limit": 20})
            matches = checkmarks(stickers)
            if matches:
                return True, matches[0]
    return False, None


def require_account_sender(session, chat_id: int) -> None:
    chat = session.get_chat(chat_id)
    kind = chat.get("type") if isinstance(chat, dict) else None
    if (not isinstance(kind, dict) or chat.get("@type") != "chat" or type(chat.get("id")) is not int or chat["id"] != chat_id
            or kind.get("@type") not in {"chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup"}):
        raise ValueError("Telegram did not provide the exact cloud chat")
    if kind["@type"] == "chatTypeSupergroup" and kind.get("is_channel") is True:
        # TDLib always reacts as the current user in broadcast channels.
        return
    sender = chat.get("message_sender_id")
    if sender is not None and sender != {"@type": "messageSenderUser", "user_id": session.user_id}:
        raise ValueError("Telegram uses a different reaction sender in this chat")
    if kind["@type"] == "chatTypeSupergroup":
        group_id = kind["supergroup_id"]
        group = session.request({"@type": "getSupergroup", "supergroup_id": group_id})
        status = group.get("status") or {}
        if (group.get("@type") != "supergroup" or group.get("id") != group_id
                or not status.get("@type") or group.get("is_administered_direct_messages_group") is True
                or status.get("is_anonymous") is True or (status.get("rights") or {}).get("is_anonymous") is True):
            raise ValueError("Telegram may react as a chat instead of the current user")


class MessageReactions:
    def __init__(self, directory: Path) -> None:
        ensure_private_dir(directory)
        self.directory = directory
        self.lock = threading.RLock()

    def _load(self, session, path: Path) -> ReactionResult:
        try:
            _assert_private_file(path)
        except FileNotFoundError:
            raise ValueError("Reaction operation not found") from None
        if path.stat().st_size > 4096:
            raise ValueError("Invalid reaction operation record")
        record = ReactionResult.model_validate_json(path.read_bytes())
        if record.operation_id != path.stem or record.user_id != session.user_id:
            raise ValueError("Reaction operation belongs to a different target or account")
        return record

    def _save(self, path: Path, record: ReactionResult) -> dict:
        state = record.model_dump(mode="json")
        _atomic_private_json(path, state)
        fsync_directory(self.directory)
        return state

    def react(self, session, request: ReactionRequest) -> dict:
        path = self.directory / (request.operation_id + ".json")
        target = request.model_dump(exclude={"operation_id", "remove"})
        with self.lock:
            try:
                path.lstat()
            except FileNotFoundError:
                pass
            else:
                record = self._load(session, path)
                if ((record.chat_id, record.message_id, record.remove)
                        != (request.chat_id, request.message_id, request.remove)):
                    raise ValueError("operation_id already belongs to a different reaction target")
                return self.status(session, request.operation_id)
            record = ReactionResult(**request.model_dump(), user_id=session.user_id)
            try:
                require_account_sender(session, request.chat_id)
                chosen = chosen_reactions(session, target)
                chosen_custom = [item["custom_emoji_id"] for item in chosen
                                 if item.get("@type") == "reactionTypeCustomEmoji"
                                 and custom_id(item.get("custom_emoji_id")) is not None]
                present = record.payload() in chosen
                if not present and (found := lookup_checkmarks(session, chosen_custom)):
                    record.custom_emoji_id = next(item for item in chosen_custom if item in found)
                    present = True
                record.observed_chosen = present
                if present is not request.remove:
                    record.status = "unchanged"
                    return self._save(path, record)
                if not request.remove:
                    # TDLib can drop an old reaction when it adds a new one at the account limit.
                    if chosen:
                        record.status, record.error = "failed", "would_risk_replacing_existing_reaction"
                        return self._save(path, record)
                    available, record.custom_emoji_id = available_checkmark(session, target)
                    if not available:
                        record.status, record.error = "failed", "checkmark_unavailable"
                        return self._save(path, record)
            except (ValueError, KeyError, TypeError, TimeoutError, RuntimeError):
                record.status, record.error = "failed", "preflight_unavailable"
                return self._save(path, record)

            # The journal must be durable before contacting Telegram.
            record.dispatched, record.error = True, "native_result_unknown"
            record.observed_chosen = None
            self._save(path, record)
            try:
                if record.remove:
                    # Names one own reaction; other own and other people's reactions stay.
                    response = session.request({"@type": "removeMessageReaction", **target,
                                                "reaction_type": record.payload()})
                else:
                    response = session.request({"@type": "addMessageReaction", **target,
                                                "reaction_type": record.payload(), "is_big": False,
                                                "update_recent_reactions": False})
                if not isinstance(response, dict) or response.get("@type") != "ok":
                    return record.model_dump(mode="json")
            except TdlibError as exc:
                if (400 <= exc.code < 500 and exc.code != 408
                        and exc.message.strip().lower() not in {"request aborted", "request_aborted"}):
                    record.status, record.error = "failed", "telegram_refused_reaction"
                    return self._save(path, record)
                return record.model_dump(mode="json")
            except (TimeoutError, RuntimeError):
                return record.model_dump(mode="json")
            record.telegram_acknowledged = True
            self._save(path, record)
            return self.status(session, request.operation_id)

    def status(self, session, operation_id: str) -> dict:
        """Resolve an uncertain result by readback of its exact target."""
        operation_id = ReactionStatusRequest(operation_id=operation_id).operation_id
        path = self.directory / (operation_id + ".json")
        with self.lock:
            record = self._load(session, path)
            if record.status == "unknown" and record.dispatched:
                try:
                    record.observed_chosen = record.payload() in chosen_reactions(
                        session, {"chat_id": record.chat_id, "message_id": record.message_id})
                except (ValueError, KeyError, TypeError, TimeoutError, RuntimeError):
                    return record.model_dump(mode="json")
                # TDLib can show an optimistic reaction before the server replies.
                if record.telegram_acknowledged and record.observed_chosen is not record.remove:
                    record.status, record.error = ("removed" if record.remove else "reacted"), None
                return self._save(path, record)
            return record.model_dump(mode="json")
