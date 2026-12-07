"""Synthetic poll writes through the durable outbox and MCP service."""
from copy import deepcopy
import uuid

import pytest
from mcp import Client
from pydantic import ValidationError

from telegram_search_mcp import paths, sending_settings
from telegram_search_mcp.outgoing import Outbox
from telegram_search_mcp.policy import Policy
from telegram_search_mcp.poll_writes import PollEdits, PreparePollEditRequest, PreparePollRequest
from telegram_search_mcp.server import create_server
from telegram_search_mcp.service_client import SharedTelegramBackend
from telegram_search_mcp.tdlib_backend import TDLibBackend
from telegram_search_mcp.tdjson import TdlibError
from telegram_search_mcp.tool_catalog import POLL_WRITE_TOOLS
from test_read_service_regressions import private_paths
from test_service import running

CHAT_ID = -1234
MESSAGE_ID = 1048576
NATIVE_WRITES = {"sendMessage", "addPollOption", "deletePollOption", "stopPoll"}


class Session:
    user_id = 45

    def __init__(self):
        self.kind = {"@type": "chatTypeBasicGroup"}
        self.resolve_to = None
        self.calls = []
        self.timeout = False
        self.fail_code = None
        self.handlers = []
        self.client = self
        self.draft = {"@type": "draftMessage", "date": 123, "content": {
            "@type": "draftMessageContentText", "text": {"text": "Other device's existing draft"}}}
        self.can_edit = self.can_delete = True
        self.answer = {"id": "Yg", "text": {"text": "Tuesday"}, "voter_count": 0, "addition_date": 7,
                       "author": {"@type": "messageSenderUser", "user_id": 45}}
        self.content = {"@type": "messagePoll", "can_add_option": True, "poll": {
            "id": "100", "question": {"text": "When?"}, "is_closed": False, "can_see_results": True,
            "total_voter_count": 3, "options": [
                {"id": "YQ", "text": {"text": "Monday"}, "voter_count": 3, "author": None},
                self.answer,
            ]}}

    def get_chat(self, chat_id, timeout=None):
        self.calls.append({"@type": "getChat", "chat_id": chat_id})
        return {"@type": "chat", "id": self.resolve_to if self.resolve_to is not None else chat_id,
                "title": "Synthetic group", "type": self.kind, "draft_message": deepcopy(self.draft)}

    def add_update_handler(self, handler):
        self.handlers.append(handler)

    def close(self):
        pass

    def request(self, payload, timeout=None):
        self.calls.append(payload)
        kind = payload["@type"]
        if kind == "getMessage":
            return {"@type": "message", "id": payload["message_id"], "chat_id": payload["chat_id"],
                    "content": deepcopy(self.content)}
        if kind == "getPollOptionProperties":
            assert payload["poll_option_id"] == self.answer["id"]
            return {"@type": "pollOptionProperties", "can_be_deleted": self.can_delete}
        if kind == "getMessageProperties":
            return {"@type": "messageProperties", "can_be_edited": self.can_edit}
        assert kind in NATIVE_WRITES, payload
        if self.timeout:
            raise TimeoutError("synthetic transport timeout")
        if self.fail_code:
            raise TdlibError({"@type": "error", "code": self.fail_code, "message": "Synthetic error"})
        if kind == "sendMessage":
            assert payload["input_message_content"]["@type"] == "inputMessagePoll"
            assert "clear_draft" not in payload["input_message_content"]
            return {"@type": "message", "chat_id": payload["chat_id"], "id": MESSAGE_ID,
                    "is_outgoing": True, "content": deepcopy(self.content)}
        return {"@type": "ok"}

    @property
    def writes(self):
        return [call for call in self.calls if call["@type"] in NATIVE_WRITES]


def backend_for(monkeypatch, tmp_path, session, allowed=lambda: True):
    monkeypatch.setattr(paths, "profile_root", lambda _: tmp_path)
    monkeypatch.setattr(Policy, "load", lambda _: object())
    monkeypatch.setattr(sending_settings, "sending_enabled", allowed)
    backend = TDLibBackend()
    monkeypatch.setattr(backend, "_ready", lambda _: session)
    monkeypatch.setattr(backend, "_verify_profile", lambda *_: None)
    return backend


def creation(**changes):
    return {"draft_id": uuid.uuid4().hex, "chat_id": CHAT_ID, "question": "When?",
            "options": ["Monday", "Tuesday"], "is_anonymous": False,
            "allows_multiple_answers": True, "allow_adding_options": True} | changes


def edit(**changes):
    return {"operation_id": uuid.uuid4().hex, "chat_id": CHAT_ID, "message_id": MESSAGE_ID,
            "action": "add_option", "option_text": "Wednesday"} | changes


@pytest.mark.parametrize("changes", [
    {"question": " "}, {"question": "x" * 256}, {"question": "one\x00two"},
    {"options": []}, {"options": [str(i) for i in range(13)]}, {"options": ["x" * 101]},
    {"options": ["Monday", " monday "]}, {"options": [" "]},
    {"is_anonymous": True, "allow_adding_options": True}, {"chat_id": True}, {"chat_id": 0},
])
def test_creation_validation(changes):
    with pytest.raises(ValidationError):
        PreparePollRequest.model_validate(creation(**changes))


def test_creation_uses_stable_id_and_exact_chat_and_preserves_chat_draft(monkeypatch, tmp_path):
    session = Session()
    draft_before = deepcopy(session.draft)
    backend = backend_for(monkeypatch, tmp_path, session)
    params = creation(question=" When? ")
    preview = backend._workflow_sync("prepare_poll", params)
    key = params["draft_id"]
    assert preview["status"] == "prepared"
    assert preview["chat_id"] == CHAT_ID
    assert preview["poll"] == {"question": "When?", "options": ["Monday", "Tuesday"],
                               "is_anonymous": False, "allows_multiple_answers": True,
                               "allow_adding_options": True}
    assert backend._outgoing_sync("status", draft_id=key)["status"] == "prepared"
    assert not session.writes
    with pytest.raises(ValueError, match="different content"):
        backend._workflow_sync("prepare_poll", params | {"chat_id": -5678})
    with pytest.raises(ValueError, match="different content"):
        backend._workflow_sync("prepare_poll", params | {"options": ["Different"]})
    with pytest.raises(ValueError, match="different content"):
        backend._outgoing_sync("prepare", draft_id=key, recipient=str(CHAT_ID), text="Text", file_path=None)
    with pytest.raises(ValueError, match="not found"):
        Outbox(tmp_path / "outbox", session.user_id).send(session, draft_id=key)

    session.resolve_to = -5678
    with pytest.raises(ValueError, match="exact poll recipient"):
        backend._outgoing_sync("send", draft_id=key)
    assert not session.writes
    session.resolve_to = None
    assert backend._outgoing_sync("send", draft_id=key)["message_id"] == MESSAGE_ID
    assert backend._outgoing_sync("send", draft_id=key)["status"] == "sent"
    payload, = session.writes
    assert payload["chat_id"] == CHAT_ID and payload["reply_to"] is None
    content = payload["input_message_content"]
    assert content["allows_multiple_answers"] and not content["is_anonymous"]
    assert content["type"]["allow_adding_options"]
    assert [option["text"]["text"] for option in content["options"]] == preview["poll"]["options"]
    assert session.draft == draft_before
    assert {call["@type"] for call in session.calls} == {"getChat", "sendMessage"}


def test_poll_send_timeout_cannot_redispatch_after_restart(monkeypatch, tmp_path):
    session = Session()
    backend = backend_for(monkeypatch, tmp_path, session)
    params = creation()
    key = params["draft_id"]
    backend._workflow_sync("prepare_poll", params)
    session.timeout = True
    assert backend._outgoing_sync("send", draft_id=key)["status"] == "unknown"
    restarted = backend_for(monkeypatch, tmp_path, session)
    assert restarted._workflow_sync("prepare_poll", params)["status"] == "unknown"
    assert restarted._outgoing_sync("status", draft_id=key)["status"] == "unknown"
    assert restarted._outgoing_sync("send", draft_id=key)["status"] == "unknown"
    assert len(session.writes) == 1


@pytest.mark.parametrize("action", ["change_question", "replace_option", "change_settings"])
@pytest.mark.parametrize("vote_count", [0, 3])
def test_tdlib_cannot_rewrite_sent_poll_even_before_votes(tmp_path, action, vote_count):
    session = Session()
    session.content["poll"]["total_voter_count"] = vote_count
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    request = PreparePollEditRequest.model_validate(edit(action=action, option_text=None))
    with pytest.raises(ValueError, match="cannot rewrite"):
        store.prepare(session, request)
    assert not session.calls


def test_add_option_after_voting_and_same_operation_replay(monkeypatch, tmp_path):
    session = Session()
    backend = backend_for(monkeypatch, tmp_path, session)
    params = edit()
    preview = backend._workflow_sync("prepare_poll_edit", params)
    key = params["operation_id"]
    assert preview["status"] == "prepared" and preview["total_voter_count"] == 3
    assert preview["option_text"]["value"] == "Wednesday"
    assert not session.writes
    session.content["poll"]["total_voter_count"] += 1
    with pytest.raises(ValueError, match="different poll edit"):
        backend._workflow_sync("prepare_poll_edit", params | {"message_id": MESSAGE_ID * 2})
    assert backend._workflow_sync("apply_poll_edit", {"operation_id": key})["status"] == "applied"
    assert backend._workflow_sync("get_poll_edit_status", {"operation_id": key})["status"] == "applied"
    assert backend._workflow_sync("apply_poll_edit", {"operation_id": key})["status"] == "applied"
    write, = session.writes
    assert write["@type"] == "addPollOption" and write["chat_id"] == CHAT_ID and write["message_id"] == MESSAGE_ID


@pytest.mark.parametrize("change", ["vote", "hidden", "original", "permission", "closed"])
def test_option_removal_requires_visible_zero_votes_and_permission(tmp_path, change):
    session = Session()
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    params = edit(action="remove_option", option_text=None, option_id=session.answer["id"])
    if change == "vote":
        session.answer["voter_count"] = 1
    elif change == "hidden":
        session.content["poll"]["can_see_results"] = False
    elif change == "original":
        session.answer["author"] = None
    elif change == "permission":
        session.can_delete = False
    else:
        session.content["poll"]["is_closed"] = True
    with pytest.raises(ValueError, match="zero vote|dynamically added|closed poll"):
        store.prepare(session, PreparePollEditRequest.model_validate(params))
    assert not session.writes


@pytest.mark.parametrize("gain_vote", [False, True])
def test_removal_rechecks_votes_before_dispatch(tmp_path, gain_vote):
    session = Session()
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    request = PreparePollEditRequest.model_validate(edit(action="remove_option", option_text=None, option_id="Yg"))
    preview = store.prepare(session, request)
    assert preview["option_text"]["value"] == "Tuesday" and preview["option_voter_count"] == 0
    if gain_vote:
        session.answer["voter_count"] = 1
    result = store.apply(session, request.operation_id)
    if gain_vote:
        assert result["status"] == "conflict" and "zero vote" in result["detail"]
        assert not session.writes
    else:
        assert result["status"] == "applied"
        assert session.writes == [{"@type": "deletePollOption", "chat_id": CHAT_ID, "message_id": MESSAGE_ID,
                                   "option_id": "Yg"}]


@pytest.mark.parametrize("failure", ["timeout", "server", "definite"])
def test_poll_edit_uncertain_dispatch_never_replays_after_restart(tmp_path, failure):
    session = Session()
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    request = PreparePollEditRequest.model_validate(edit(action="close", option_text=None))
    store.prepare(session, request)
    session.timeout = failure == "timeout"
    session.fail_code = {"server": 503, "definite": 403}.get(failure)
    status = "failed" if failure == "definite" else "unknown"
    assert store.apply(session, request.operation_id)["status"] == status
    restarted = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    assert restarted.status(session, request.operation_id)["status"] == status
    assert restarted.apply(session, request.operation_id)["status"] == status
    assert session.writes == [{"@type": "stopPoll", "chat_id": CHAT_ID, "message_id": MESSAGE_ID,
                               "reply_markup": None}]


def test_poll_edit_fails_closed_when_poll_off_or_changed(tmp_path):
    session = Session()
    enabled = True
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: enabled)
    request = PreparePollEditRequest.model_validate(edit())
    store.prepare(session, request)
    enabled = False
    with pytest.raises(ValueError, match="Sending is disabled"):
        store.apply(session, request.operation_id)
    enabled = True
    session.content["poll"]["options"].reverse()
    assert store.apply(session, request.operation_id)["status"] == "conflict"
    assert not session.writes


@pytest.mark.asyncio
async def test_mcp_poll_writes_use_the_existing_send_and_status_tools(monkeypatch, tmp_path, private_paths):
    session = Session()
    backend = backend_for(monkeypatch, tmp_path, session)
    async with running(private_paths, backend):
        shared = SharedTelegramBackend(paths=private_paths, autostart=False)
        async with Client(create_server(shared, enable_sending=False)) as client:
            assert set(POLL_WRITE_TOOLS).isdisjoint(t.name for t in (await client.list_tools()).tools)
        async with Client(create_server(shared, enable_sending=True)) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert set(POLL_WRITE_TOOLS) <= tools
            params = creation()
            result = await client.call_tool("telegram_prepare_poll", params)
            assert result.structured_content["status"] == "prepared"
            req = {"draft_id": params["draft_id"]}
            assert (await client.call_tool("telegram_send_message", req)).structured_content["status"] == "sent"
            assert (await client.call_tool("telegram_get_send_status", req)).structured_content["status"] == "sent"
            refused = await client.call_tool("telegram_prepare_poll_edit", edit(action="change_question", option_text=None))
            assert refused.is_error and any("cannot rewrite" in item.text for item in refused.content)
            params = edit()
            req = {"operation_id": params["operation_id"]}
            assert (await client.call_tool("telegram_prepare_poll_edit", params)).structured_content["status"] == "prepared"
            assert (await client.call_tool("telegram_apply_poll_edit", req)).structured_content["status"] == "applied"
            assert (await client.call_tool("telegram_get_poll_edit_status", req)).structured_content["status"] == "applied"
    assert [p["@type"] for p in session.writes] == ["sendMessage", "addPollOption"]


def test_poll_edit_operation_is_bound_to_account(tmp_path):
    session = Session()
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    request = PreparePollEditRequest.model_validate(edit())
    store.prepare(session, request)
    other_account = Session()
    other_account.user_id = 995
    with pytest.raises(ValueError, match="different Telegram account"):
        store.apply(other_account, request.operation_id)
    restarted = PollEdits(tmp_path / "poll-edits", other_account.user_id, can_dispatch=lambda: True)
    with pytest.raises(ValueError, match="different target or account"):
        restarted.status(other_account, request.operation_id)
    assert not other_account.calls


def test_add_option_requires_open_answers(tmp_path):
    session = Session()
    session.content["can_add_option"] = False
    store = PollEdits(tmp_path / "poll-edits", session.user_id, can_dispatch=lambda: True)
    with pytest.raises(ValueError, match="open-answer poll"):
        store.prepare(session, PreparePollEditRequest.model_validate(edit()))
    assert not session.writes
