"""Synthetic macOS confirmation tests. No operating system dialogs or Telegram."""
import asyncio
from unittest.mock import AsyncMock, Mock

from mcp import Client
import pytest

from telegram_search_mcp import confirmed_send as mod
from telegram_search_mcp.server import create_server
from telegram_search_mcp.tool_catalog import advertised_tools

ID = "a" * 32
SEND = "telegram_send_with_confirmation"
FORWARD = "telegram_forward_with_confirmation"
POLL = "telegram_poll_with_confirmation"
ARGS = {"recipient": "self", "text": "Test", "draft_id": ID}


@pytest.fixture
def backend(monkeypatch):
    draft = dict(draft_id=ID, status="prepared", chat_id=100, chat_title="Local\nTest",
                 text="Test", file_name=None, file_size=None, file_sha256=None,
                 message_id=None, detail="prepared")
    backend = AsyncMock()
    backend.prepare_message.return_value = draft
    backend.prepare_forward.return_value = dict(draft, text="Forward from chat 123")
    backend.prepare_poll.return_value = dict(draft, poll={"question": "Test", "options": ["A", "B"]})
    backend.get_send_status.return_value = draft.copy()
    backend.send_message.return_value = dict(draft, status="sent", message_id=45)
    monkeypatch.setattr(mod, "sending_enabled", Mock(return_value=True))
    monkeypatch.setattr(mod, "ask_mac", AsyncMock(return_value=False))
    return backend


@pytest.mark.asyncio
async def test_catalog_and_read_policy(backend):
    tools = await mod.create_companion(backend).list_tools()
    assert {t.name for t in tools} == {SEND, FORWARD, POLL}
    assert all(t.annotations.read_only_hint is False for t in tools)
    normal = await create_server(backend, enable_sending=True).list_tools()
    assert {t.name for t in normal} == set(advertised_tools(sending=True))
    reads = {t.name for t in normal if t.annotations.read_only_hint}
    assert {"telegram_list_chats", "telegram_search_chat_messages", "telegram_get_message",
            "telegram_get_chat_history", "telegram_get_send_status"} <= reads
    assert not reads.intersection({"telegram_send_message", "telegram_edit_message",
        "telegram_set_chat_draft", "telegram_prepare_message", "telegram_react_to_message"})


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args,expected", [
    (SEND, ARGS, "Test"),
    (FORWARD, dict(draft_id=ID, recipient="self", from_chat_id=123, message_id=1), "Forward from chat 123"),
    (POLL, dict(draft_id=ID, chat_id=100, question="Test", options=["A", "B"]), '"B"'),
])
async def test_cancel_never_dispatches(backend, tool, args, expected):
    async with Client(mod.create_companion(backend, russian=True)) as client:
        result = await client.call_tool(tool, args)
    assert result.is_error
    mod.ask_mac.assert_awaited_once()
    info = mod.ask_mac.await_args.args[0]
    assert expected in info["body"]
    assert info["recipient"] == r"ID 100  ·  Local\nTest"
    assert info["cancel"] == "Отмена"
    backend.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirm_recheck_and_replay(backend):
    mod.ask_mac.return_value = True
    async with Client(mod.create_companion(backend)) as client:
        first = await client.call_tool(SEND, ARGS)
        assert not first.is_error and first.structured_content["status"] == "sent"
        backend.prepare_message.return_value = backend.send_message.return_value
        replay = await client.call_tool(SEND, ARGS)
        assert replay.structured_content["status"] == "sent"
    mod.ask_mac.assert_awaited_once()
    backend.get_send_status.assert_awaited_once_with(draft_id=ID)
    backend.send_message.assert_awaited_once_with(draft_id=ID)


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["disabled", "revoked", "changed", "wrong_id", "error", "unknown"])
async def test_fail_closed(backend, reason):
    mod.ask_mac.return_value = True
    if reason == "disabled":
        mod.sending_enabled.return_value = False
    if reason == "revoked":
        mod.sending_enabled.side_effect = [True, False]
    if reason == "changed":
        backend.get_send_status.return_value.update(chat_id=101)
    if reason == "wrong_id":
        backend.prepare_message.return_value.update(draft_id="b" * 32)
    if reason == "error":
        mod.ask_mac.side_effect = OSError("no UI")
    if reason == "unknown":
        backend.prepare_message.return_value.update(status="unknown")
    async with Client(mod.create_companion(backend)) as client:
        result = await client.call_tool(SEND, ARGS)
    assert result.is_error or result.structured_content["status"] == "unknown"
    if reason in {"disabled", "wrong_id", "unknown"}:
        mod.ask_mac.assert_not_awaited()
    backend.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("code,out,ok", [(0, b"confirmed\n", True), (1, b"confirmed", False),
                                      (0, b"cancelled", False), (0, b"", False), (None, None, False)])
async def test_dialog_requires_success_and_exact_response(monkeypatch, code, out, ok):
    process = Mock(returncode=code, communicate=AsyncMock(return_value=(out, None)), wait=AsyncMock())
    if code is None:
        process.communicate.side_effect = TimeoutError
    start = AsyncMock(return_value=process)
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    assert await mod.ask_mac({"body": "private text"}) is ok
    assert "private text" not in repr(start.call_args)
    assert b"private text" in process.communicate.await_args.args[0]
    assert process.kill.called == (code is None)
