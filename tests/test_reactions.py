"""Exact checkmark dispatch over MCP and the service, using synthetic Telegram state."""
import asyncio
import json
import uuid

from mcp import Client
import pytest
from pydantic import ValidationError

from telegram_search_mcp import paths
from telegram_search_mcp.policy import Policy
from telegram_search_mcp.reactions import MessageReactions, ReactionRequest
from telegram_search_mcp.server import create_server
from telegram_search_mcp.service_client import SharedTelegramBackend
from telegram_search_mcp.tdjson import TdlibError
from telegram_search_mcp.tdlib_backend import TDLibBackend
from test_read_service_regressions import private_paths
from test_service import running

CHAT_ID = -1001234567890
MESSAGE_ID = 76 << 20
TARGET = {"chat_id": CHAT_ID, "message_id": MESSAGE_ID}
STANDARD = {"@type": "reactionTypeEmoji", "emoji": "✅"}
OTHER = {"@type": "reactionTypeEmoji", "emoji": "👍"}
CUSTOM_ID = "5172345678901234567"
CUSTOM = {"@type": "reactionTypeCustomEmoji", "custom_emoji_id": CUSTOM_ID}


def custom_sticker(emoji="✅"):
    return {"@type": "sticker", "emoji": emoji,
            "full_type": {"@type": "stickerFullTypeCustomEmoji", "custom_emoji_id": CUSTOM_ID}}


class Native:
    user_id = 123

    def __init__(self):
        self.sender = None
        self.chat_type = {"@type": "chatTypeSupergroup", "supergroup_id": 1234567890, "is_channel": False}
        self.group_status = {"@type": "chatMemberStatusMember"}
        self.reactions = []
        self.available = [STANDARD]
        self.custom_allowed = False
        self.premium = True
        self.custom_stickers = [custom_sticker()]
        self.wrong_message = False
        self.calls = []
        self.on_dispatch = None

    def get_chat(self, chat_id, timeout=None):
        assert chat_id == CHAT_ID
        return {"@type": "chat", "id": chat_id, "type": self.chat_type, "message_sender_id": self.sender}

    def request(self, payload, timeout=None):
        self.calls.append(payload)
        operation = payload["@type"]
        if operation in {"getMessage", "getMessageAvailableReactions", "addMessageReaction", "removeMessageReaction"}:
            assert {key: payload[key] for key in TARGET} == TARGET
        if operation == "getMessage":
            return {"@type": "message", "id": MESSAGE_ID + self.wrong_message, "chat_id": CHAT_ID,
                    "interaction_info": {"@type": "messageInteractionInfo", "reactions": {
                        "@type": "messageReactions", "reactions": [
                            {"@type": "messageReaction", "type": reaction, "is_chosen": chosen}
                            for reaction, chosen in self.reactions]}}}
        if operation == "getMessageAvailableReactions":
            return {"@type": "availableReactions", "allow_custom_emoji": self.custom_allowed,
                    "top_reactions": [{"@type": "availableReaction", "type": reaction, "needs_premium": False}
                                      for reaction in self.available],
                    "recent_reactions": [], "popular_reactions": []}
        if operation == "getSupergroup":
            assert payload["supergroup_id"] == self.chat_type["supergroup_id"]
            return {"@type": "supergroup", "id": payload["supergroup_id"], "status": self.group_status}
        if operation == "getOption":
            assert payload["name"] == "is_premium"
            return {"@type": "optionValueBoolean", "value": self.premium}
        if operation == "getCustomEmojiStickers":
            assert payload["custom_emoji_ids"] == [CUSTOM_ID]
            return {"@type": "stickers", "stickers": self.custom_stickers}
        if operation == "searchStickers":
            assert payload["emojis"] == "✅" and payload["sticker_type"] == {"@type": "stickerTypeCustomEmoji"}
            return {"@type": "stickers", "stickers": self.custom_stickers}
        if operation == "removeMessageReaction":
            if self.on_dispatch is not None:
                self.on_dispatch(payload)
            self.reactions.remove((payload["reaction_type"], True))
            return {"@type": "ok"}
        assert operation == "addMessageReaction", payload
        if self.on_dispatch is not None:
            self.on_dispatch(payload)
        self.reactions.append((payload["reaction_type"], True))
        return {"@type": "ok"}

    @property
    def dispatches(self):
        return [payload for payload in self.calls if payload["@type"] == "addMessageReaction"]


def request():
    return ReactionRequest(operation_id=uuid.uuid4().hex, **TARGET)


@pytest.mark.parametrize("mode", ["standard", "listed_custom", "search_custom"])
def test_dispatch_and_same_target_replay(tmp_path, mode):
    native = Native()
    native.reactions = [(STANDARD, False)]
    if mode != "standard":
        native.available = [CUSTOM] if mode == "listed_custom" else [OTHER]
        native.custom_allowed = mode == "search_custom"
    spec = request()
    directory = tmp_path / "reactions"

    def check_journal(_):
        record = json.loads((directory / (spec.operation_id + ".json")).read_text())
        assert record["dispatched"] and record["status"] == "unknown"

    native.on_dispatch = check_journal
    result = MessageReactions(directory).react(native, spec)
    assert result["status"] == "reacted" and result["observed_chosen"] is True
    assert native.dispatches == [{"@type": "addMessageReaction", **TARGET,
                                  "reaction_type": STANDARD if mode == "standard" else CUSTOM,
                                  "is_big": False, "update_recent_reactions": False}]

    restarted = MessageReactions(directory)
    assert restarted.react(native, spec) == restarted.status(native, spec.operation_id) == result
    assert len(native.dispatches) == 1
    with pytest.raises(ValueError, match="different reaction target"):
        restarted.react(native, spec.model_copy(update={"message_id": MESSAGE_ID + 1}))
    native.user_id += 1
    with pytest.raises(ValueError, match="different target or account"):
        restarted.status(native, spec.operation_id)


@pytest.mark.parametrize("reaction", [STANDARD, CUSTOM])
def test_already_selected_checkmark_is_unchanged_under_new_id(tmp_path, reaction):
    native = Native()
    native.reactions = [(reaction, True)]
    assert MessageReactions(tmp_path / "reactions").react(native, request())["status"] == "unchanged"
    assert not native.dispatches


@pytest.mark.parametrize("mode", ["wrong_target", "chosen_other", "other_sender", "secret", "unavailable",
                                  "nonpremium", "similar_emoji", "anonymous_admin"])
def test_preflight_sends_nothing_when_checkmark_cannot_be_added(tmp_path, mode):
    native = Native()
    if mode == "wrong_target":
        native.wrong_message = True
    elif mode == "chosen_other":
        native.reactions = [(OTHER, True)]
    elif mode == "other_sender":
        native.sender = {"@type": "messageSenderChat", "chat_id": CHAT_ID}
    elif mode == "anonymous_admin":
        native.group_status = {"@type": "chatMemberStatusAdministrator", "rights": {"is_anonymous": True}}
    elif mode == "secret":
        native.chat_type = {"@type": "chatTypeSecret"}
    else:
        native.available = [OTHER]
        native.custom_allowed = mode != "unavailable"
        native.premium = mode != "nonpremium"
        native.custom_stickers = [custom_sticker("✔️")]
    assert MessageReactions(tmp_path / "reactions").react(native, request())["status"] == "failed"
    assert not native.dispatches


@pytest.mark.parametrize("field,value", [("chat_id", 0), ("message_id", False), ("message_id", "32"),
                                        ("message_id", 2**53), ("operation_id", "../reaction")])
def test_ids_are_strict_and_native(field, value):
    values = request().model_dump()
    values[field] = value
    with pytest.raises(ValidationError):
        ReactionRequest.model_validate(values)


def test_timeout_status_reads_exact_target_without_retry(tmp_path):
    native = Native()
    spec = request()

    def lost_reply(_):
        raise TimeoutError

    native.on_dispatch = lost_reply
    assert MessageReactions(tmp_path / "reactions").react(native, spec)["status"] == "unknown"
    restarted = MessageReactions(tmp_path / "reactions")
    assert restarted.react(native, spec)["status"] == "unknown"
    # A reaction from a different user is insufficient evidence.
    native.reactions = [(STANDARD, False)]
    assert restarted.status(native, spec.operation_id)["status"] == "unknown"
    native.reactions = [(STANDARD, True)]
    observed = restarted.status(native, spec.operation_id)
    assert observed["status"] == "unknown" and observed["observed_chosen"] is True
    assert observed["telegram_acknowledged"] is False
    assert len(native.dispatches) == 1


def test_native_rejection_remains_failed(tmp_path):
    native = Native()
    spec = request()

    def denied(_):
        raise TdlibError({"code": 403, "message": "CHAT_WRITE_FORBIDDEN"})

    native.on_dispatch = denied
    store = MessageReactions(tmp_path / "reactions")
    result = store.react(native, spec)
    assert result["error"] == "telegram_refused_reaction"
    assert result["status"] == "failed"
    assert store.react(native, spec) == result
    assert len(native.dispatches) == 1


@pytest.mark.asyncio
async def test_two_default_mcp_clients_share_one_exact_dispatch(private_paths, tmp_path, monkeypatch):
    native = Native()
    backend = TDLibBackend()
    policy = Policy(api_id=123, expected_user_id=native.user_id)
    monkeypatch.setattr(Policy, "load", classmethod(lambda cls, profile="default": policy))
    monkeypatch.setattr(backend, "_ready", lambda *args: native)
    monkeypatch.setattr(backend, "_verify_profile", lambda *args: None)
    monkeypatch.setattr(paths, "profile_root", lambda profile="default": tmp_path)
    spec = request()
    async with running(private_paths, backend):
        proxy = SharedTelegramBackend(paths=private_paths, autostart=False)
        async with Client(create_server(proxy)) as first, Client(create_server(proxy)) as second:
            replies = await asyncio.gather(*(client.call_tool("telegram_react_to_message", spec.model_dump())
                                             for client in (first, second)))
            status = await second.call_tool("telegram_get_reaction_status", {"operation_id": spec.operation_id})
            assert not status.is_error and status.structured_content["status"] == "reacted"
            assert all(not reply.is_error and reply.structured_content == status.structured_content
                       for reply in replies), replies
    assert len(native.dispatches) == 1


def removals(native):
    return [payload for payload in native.calls if payload["@type"] == "removeMessageReaction"]


@pytest.mark.parametrize("mark", [STANDARD, CUSTOM])
def test_removal_drops_only_the_own_checkmark_once(tmp_path, mark):
    native = Native()
    native.reactions = [(OTHER, True), (mark, True), (STANDARD, False)]
    spec = request().model_copy(update={"remove": True})
    box = MessageReactions(tmp_path / "reactions")
    result = box.react(native, spec)
    assert result["status"] == "removed" and result["observed_chosen"] is False
    assert native.reactions == [(OTHER, True), (STANDARD, False)] and not native.dispatches
    assert removals(native) == [{"@type": "removeMessageReaction", **TARGET, "reaction_type": mark}]
    assert box.react(native, spec) == result and len(removals(native)) == 1
    with pytest.raises(ValueError, match="different reaction target"):
        box.react(native, spec.model_copy(update={"remove": False}))


def test_removal_without_an_own_checkmark_changes_nothing(tmp_path):
    native = Native()
    native.reactions = [(OTHER, True), (STANDARD, False)]
    result = MessageReactions(tmp_path / "reactions").react(native, request().model_copy(update={"remove": True}))
    assert result["status"] == "unchanged" and result["observed_chosen"] is False
    assert not removals(native) and not result["dispatched"]


@pytest.mark.parametrize("error,status", [(TimeoutError(), "unknown"), (TdlibError({"code": 400, "message": "refused"}), "failed")])
def test_removal_reports_an_uncertain_or_refused_result(tmp_path, error, status):
    native = Native()
    native.reactions = [(STANDARD, True)]

    def fail(_):
        raise error

    native.on_dispatch = fail
    spec = request().model_copy(update={"remove": True})
    box = MessageReactions(tmp_path / "reactions")
    assert box.react(native, spec)["status"] == status
    assert box.react(native, spec)["status"] == status and len(removals(native)) == 1


def test_plain_reaction_results_keep_the_shape_known_to_older_clients(tmp_path):
    from telegram_search_mcp.wire import encode_result
    result = MessageReactions(tmp_path / "reactions").react(Native(), request())
    assert "remove" not in encode_result("react_to_message", result)
