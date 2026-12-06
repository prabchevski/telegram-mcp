"""Normal MCP proxy and private service entry points for the new workflows."""
import pytest
from mcp import Client

from telegram_search_mcp import paths, sending_settings
from telegram_search_mcp.server import create_server
from telegram_search_mcp.service_client import SharedTelegramBackend
from telegram_search_mcp.workflows import WorkflowMethods, execute
from test_chat_changes import CHAT, new, observing
from test_chat_navigation import CHANNEL, MESSAGE, NativeSession, link_info, telegram_message
from test_poll_audience import TARGET, Session
from test_read_service_regressions import private_paths
from test_scheduled_edits import CHAT_ID, OPERATION_ID, QueueSession
from test_service import ThreadBackend, running


@pytest.mark.asyncio
async def test_navigation_members_schedule_and_change_round_trip(private_paths, tmp_path, monkeypatch):
    native = telegram_message(CHANNEL)
    navigation = NativeSession(
        getInternalLinkType={"@type": "internalLinkTypeMessage", "url": "tg://resolve?domain=ExampleChannel&post=55"},
        getMessageLinkInfo=link_info(CHANNEL, native),
        getMessage=native,
    )
    roster = Session()
    roster.user_id = 99
    queue = QueueSession()
    profile = tmp_path.resolve() / "native"
    paths.ensure_private_dir(profile)
    monkeypatch.setattr(paths, "profile_root", lambda profile_name: profile)
    monkeypatch.setattr(sending_settings, "sending_enabled", lambda: True)

    with observing(profile / "chat-changes") as (observer, updates):
        class Backend(WorkflowMethods, ThreadBackend):
            profile = "default"

            def _chat_change_feed(self, session):
                assert session is updates
                return observer

            async def _workflow(self, operation, params):
                session = {
                    "resolve_message_link": navigation, "list_chat_members": roster,
                    "get_chat_changes": updates,
                }.get(operation, queue)
                return execute(self, session, operation, params)

        async with running(private_paths, Backend()):
            shared = SharedTelegramBackend(paths=private_paths, autostart=False)
            async with Client(create_server(shared, enable_sending=True)) as client:
                async def call(tool, **params):
                    response = await client.call_tool("telegram_" + tool, params)
                    assert not response.is_error, response.content
                    return response.structured_content

                linked = await call("resolve_message_link", url="https://t.me/ExampleChannel/55")
                assert (linked["chat_id"], linked["message_id"]) == (CHANNEL, MESSAGE)
                members = await call("list_chat_members", chat_id=TARGET["chat_id"])
                assert members["complete"] and members["public_usernames_for_copy"] == "@one_public"

                baseline = await call("get_chat_changes", chat_id=CHAT)
                updates.emit(new(1048576))
                page = await call("get_chat_changes", chat_id=CHAT, cursor=baseline["next_cursor"])
                assert [item["message_id"] for item in page["items"]] == [1048576]
                stopped = await call("get_chat_changes", chat_id=CHAT, cursor=page["next_cursor"], stop=True)
                assert not stopped["active"] and stopped["next_cursor"] is None

                preview = await call("prepare_scheduled_message_change", chat_id=CHAT_ID,
                    message_id=queue.rows[0]["id"], operation_id=OPERATION_ID, action="cancel")
                assert preview["status"] == "prepared" and not queue.mutations
                result = await call("apply_scheduled_message_change", operation_id=OPERATION_ID)
                assert result["status"] == "removed_from_queue"
                status = await call("get_scheduled_message_change_status", operation_id=OPERATION_ID)
                assert status["status"] == "removed_from_queue" and len(queue.mutations) == 1
