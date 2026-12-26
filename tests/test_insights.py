"""Cross-layer checks with synthetic data. No credentials, native session, or network."""
from pathlib import Path
import json
import uuid

import pytest
from mcp import Client
from pydantic import ValidationError

from telegram_search_mcp import checklists, file_speech, insights, sending_settings
from telegram_search_mcp.chat_navigation import list_forum_topics, ListForumTopicsRequest
from telegram_search_mcp.navigation import Navigation, SearchRequest, message_record
from telegram_search_mcp.server import create_server
from telegram_search_mcp.service_client import SharedTelegramBackend
from telegram_search_mcp.tdjson import TdlibError
from telegram_search_mcp.tdlib_backend import _extract_text
from test_poll_writes import backend_for
from test_read_service_regressions import private_paths
from test_service import running

CHAT = -1001234567890
MID = 1048576
TARGET = dict(chat_id=CHAT, message_id=MID)
AUDIO = b"OggS\x00" + bytes(21) + bytes([1, 19]) + b"OpusHead" + bytes(11)


def msg(chat=CHAT, mid=MID):
    return {"@type": "message", "chat_id": chat, "id": mid, "date": 1780000000, "is_outgoing": True,
            "content": {"@type": "messageChecklist", "list": {
                "title": {"text": "Agenda"}, "tasks": [{"id": 3, "text": {"text": "Finish"},
                "completion_date": 0}], "can_mark_tasks_as_done": True, "can_add_tasks": True}}}


class Session:
    user_id = 45

    def __init__(self):
        self.client = self
        self.saved_topics = insights.SavedTopics()
        self.calls = []
        self.premium = True
        self.kind = "chatTypeSupergroup"
        self.message = msg()
        self.timeout = False
        self.visible = True
        self.feed = True

    def add_update_handler(self, handler):
        pass

    def close(self):
        pass

    def get_chat(self, chat_id, timeout=None):
        return {"@type": "chat", "id": chat_id, "title": "Synthetic", "type": {
            "@type": self.kind, "is_channel": chat_id == -54, "supergroup_id": 5}}

    def request(self, p, timeout=None):
        self.calls.append(p)
        k = p["@type"]
        if k == "getOption":
            return {"value": {"is_newsfeed_available": self.feed, "need_premium_for_newsfeed": True,
                              "checklist_task_count_max": "30", "checklist_title_length_max": "255",
                              "checklist_task_text_length_max": "100"}[p["name"]]}
        if k == "getMe":
            return {"is_premium": self.premium}
        if k == "getSupergroup":
            return {"is_direct_messages_group": False}
        if k == "getMessage":
            return self.message
        if k == "getMessageProperties":
            return {"can_get_viewers": self.visible, "can_get_read_date": self.visible,
                    "can_add_tasks": True, "can_mark_tasks_as_done": True}
        if k == "getMessageReadDate":
            return {"@type": "messageReadDateRead", "read_date": 44}
        if k == "getMessageViewers":
            return {"viewers": [{"user_id": 2, "view_date": 44}]}
        if k == "getMessageAddedReactions":
            return {"next_offset": "second", "reactions": [{"type": {"@type": "reactionTypeEmoji",
                    "emoji": "✅"}, "sender_id": {"user_id": 42}, "date": 23}]}
        if k == "getChatEventLog":
            return {"events": [{"id": "9007199254740997", "date": 12, "member_id": {"user_id": 5},
                                "action": {"@type": "chatEventMessageDeleted", "message": {
                                    "id": MID, "text": "not for the client"}}}]}
        if k == "getChatMessageCounts":
            return {"counts": [-1] + [4] * (len(p["filters"]) - 1)}
        if k == "loadSavedMessagesTopics":
            self.saved_topics.observe({"@type": "updateSavedMessagesTopic", "topic": {
                "id": CHAT, "order": "33", "is_pinned": True, "type": {
                    "@type": "savedMessagesTopicTypeSavedFromChat", "chat_id": CHAT}}})
            raise TdlibError({"code": 404})
        if k == "getSavedMessagesTopicHistory":
            return {"messages": [msg(self.user_id)]}
        if k == "getNewsfeed":
            return {"messages": [msg(-54), msg(-54, MID - 10)]}
        if k == "getSpeechRecognitionLanguages":
            return {"language_codes": ["ru", "pt"]}
        if k == "recognizeSpeechInFile":
            assert Path(p["audio_file"]["path"]).read_bytes() == AUDIO
            if self.timeout:
                raise TimeoutError
            return {"text": "synthetic"}
        if k == "searchChatMessages":
            return {"messages": [], "next_from_message_id": 0}
        if k == "getForumTopics":
            return {"total_count": 0, "topics": [], "next_offset_date": 0, "next_offset_message_id": 0,
                    "next_offset_forum_topic_id": 0}
        if k in {"addChecklistTasks", "markChecklistTasksAsDone"}:
            if self.timeout:
                raise TimeoutError
            return {"@type": "ok"}
        if k == "sendMessage":
            assert p["input_message_content"]["@type"] == "inputMessageChecklist"
            return msg()
        raise AssertionError(k)


@pytest.mark.parametrize("kind,native", [
    ("poll", "Poll"), ("all_mentions", "Mention"), ("mention", "UnreadMention"),
    ("unread_reaction", "UnreadReaction"), ("unread_poll_vote", "UnreadPollVote")])
def test_search_filters(kind, native):
    session = Session()
    Navigation().messages(session, SearchRequest(chat_id=CHAT, media_type=kind))
    assert session.calls[-1]["filter"]["@type"] == "searchMessagesFilter" + native
    if native.startswith("Unread"):
        with pytest.raises(ValidationError):
            SearchRequest(chat_id=CHAT, media_type=kind, sender_id=5)


def test_forum_filters():
    session = Session()
    req = ListForumTopicsRequest(chat_id=CHAT, state="open", icon_custom_emoji_id="123123123123123123")
    list_forum_topics(session, req)
    assert session.calls[-1]["exclude_closed"] and not session.calls[-1]["exclude_open"]
    assert session.calls[-1]["icon_custom_emoji_id"] == req.icon_custom_emoji_id
    session.kind = "chatTypePrivate"
    with pytest.raises(ValueError):
        list_forum_topics(session, req)


def test_caption_only_and_plain_tasks():
    row = msg()
    assert "[ ] Finish" in _extract_text(row["content"])[0]
    row["content"] = {"@type": "messageWidget", "html": "private", "public_data": "hidden"}
    assert _extract_text(row["content"])[0] == "[HTML widget]"
    row["content"]["caption"] = {"text": "visible"}
    assert message_record(row, {}).text.value == "visible"
    assert _extract_text(row["content"]) == ("visible", "messageWidget")
    assert _extract_text({"@type": "messagePoll", "poll": {"question": {"text": "When?"}}})[0] == "When?"


def test_restricted_results_and_feed_gates():
    session = Session()
    session.visible = False
    result = insights.engagement(session, insights.Engagement(**TARGET))
    assert result.viewers is result.reactions is None and result.read_state == "unavailable"
    session.feed = False
    assert insights.newsfeed(session, insights.Feed()).unavailable == "not_enabled"
    session.feed, session.premium = True, False
    assert insights.newsfeed(session, insights.Feed()).unavailable == "premium_required"
    assert not any(p["@type"] in {"getNewsfeed", "getMessageViewers", "getMessageReadDate"} for p in session.calls)
    session.kind = "chatTypeSecret"
    with pytest.raises(ValueError):
        insights.engagement(session, insights.Engagement(**TARGET))


def test_cursor_scope_and_paging():
    session = Session()
    first = insights.newsfeed(session, insights.Feed(limit=1, from_read_position=True))
    second = insights.newsfeed(session, insights.Feed(limit=1, cursor=first.next_cursor, from_read_position=True))
    assert second.items[0].message_id == MID - 10
    assert session.calls[-1]["from_read_position"] is False
    with pytest.raises(ValueError):
        insights.newsfeed(session, insights.Feed(cursor=first.next_cursor))
    session.user_id += 1
    with pytest.raises(ValueError):
        insights.newsfeed(session, insights.Feed(cursor=first.next_cursor, from_read_position=True))


def test_audio_validation_and_cleanup(tmp_path):
    session = Session()
    source = tmp_path.resolve() / "note.ogg"
    req = file_speech.Audio(file_path=str(source))
    directory = tmp_path / "uploads"
    for payload in [b"not audio", AUDIO + bytes(1_000_000)]:
        source.write_bytes(payload)
        with pytest.raises(ValueError):
            file_speech.transcribe_file(session, req, directory)
    assert not session.calls
    source.write_bytes(AUDIO)
    session.timeout = True
    with pytest.raises(TimeoutError):
        file_speech.transcribe_file(session, req, directory)
    assert not list(directory.iterdir()) and source.read_bytes() == AUDIO


@pytest.mark.parametrize("scenario", ["changed", "revoked", "timeout", "add", "reopen", "expired"])
def test_edit_guards(tmp_path, scenario, monkeypatch):
    session = Session()
    directory = tmp_path / "edits"
    action = scenario if scenario in ("add", "reopen") else "complete"
    if action == "reopen":
        session.message["content"]["list"]["tasks"][0]["completion_date"] = 123
    op = checklists.EditId(operation_id=uuid.uuid4().hex)
    params = {"new_tasks": ["Next"]} if action == "add" else {"task_ids": [3]}
    req = checklists.Change(**op.model_dump(), **TARGET, action=action, **params)
    before = checklists.edit(session, "prepare_checklist_edit", req, directory, lambda: True)
    assert before.status == "prepared"
    if scenario == "changed":
        session.message["content"]["list"]["title"]["text"] = "Changed"
    if scenario == "expired":
        monkeypatch.setattr(checklists.time, "time", lambda: before.expires_at + 1)
    if scenario == "revoked":
        with pytest.raises(ValueError):
            checklists.edit(session, "apply_checklist_edit", op, directory, lambda: False)
        assert not any("Checklist" in call["@type"] for call in session.calls)
        return
    session.timeout = scenario == "timeout"
    for _ in range(2):
        result = checklists.edit(session, "apply_checklist_edit", op, directory, lambda: True)
        assert result.status == {"changed": "conflict", "expired": "expired",
                                 "timeout": "unknown"}.get(scenario, "applied")
    writes = [p for p in session.calls if "Checklist" in p["@type"]]
    assert len(writes) == (0 if scenario in ("expired", "changed") else 1)
    if action == "add":
        assert writes[0]["tasks"][0]["id"] == 4
    if action == "reopen":
        assert writes[0]["marked_as_not_done_task_ids"] == [3]


@pytest.mark.asyncio
async def test_mcp_and_private_wire(monkeypatch, tmp_path, private_paths):
    session = Session()
    session.message["interaction_info"] = {"reactions": {"can_get_added_reactions": True, "reactions": []}}
    backend = backend_for(monkeypatch, tmp_path, session)
    audio = tmp_path.resolve() / "synthetic.ogg"
    audio.write_bytes(AUDIO)
    async with running(private_paths, backend):
        shared = SharedTelegramBackend(paths=private_paths, autostart=False)
        async with Client(create_server(shared, enable_sending=True)) as client:
            async def call(name, **kwargs):
                result = await client.call_tool("telegram_" + name, kwargs)
                assert not result.is_error, result.content
                return result.structured_content

            stats = await call("get_message_engagement", **TARGET)
            assert stats["read_date"] == 44 and stats["viewers"][0]["user_id"] == 2
            assert stats["reactions"][0]["sender_id"] == 42
            topic = (await call("list_saved_topics"))["items"][0]
            assert topic["source_chat_id"] == CHAT
            history = await call("get_saved_topic_history", topic_id=topic["topic_id"])
            assert history["items"][0]["chat_id"] == session.user_id
            log = await call("get_chat_event_log", chat_id=CHAT)
            assert log["items"][0]["actor_id"] == 5 and "not for the client" not in json.dumps(log)
            counts = await call("get_chat_message_counts", chat_id=CHAT, topic_id=12, local_only=True)
            assert counts["counts"]["Document"] is None and counts["counts"]["Poll"] == 4
            assert (await call("get_newsfeed"))["items"][0]["chat_id"] == -54
            assert (await call("get_speech_recognition_languages"))["language_codes"] == ["ru", "pt"]
            assert (await call("transcribe_file", file_path=str(audio)))["transcript"]["value"] == "synthetic"
            assert (await call("get_checklist", **TARGET))["tasks"][0]["task_id"] == 3
            draft = dict(draft_id=uuid.uuid4().hex)
            assert (await call("prepare_checklist", **draft, chat_id=CHAT, title="List", tasks=["Task"]))["status"] == "prepared"
            assert (await call("send_message", **draft))["status"] == "sent"
            assert (await call("get_send_status", **draft))["status"] == "sent"
            op = dict(operation_id=uuid.uuid4().hex)
            assert (await call("prepare_checklist_edit", **TARGET, **op, action="complete", task_ids=[3]))["status"] == "prepared"
            assert (await call("apply_checklist_edit", **op))["status"] == "applied"
            assert (await call("get_checklist_edit_status", **op))["status"] == "applied"
            monkeypatch.setattr(sending_settings, "sending_enabled", lambda: False)
            denied = await client.call_tool("telegram_prepare_checklist", dict(
                draft_id=uuid.uuid4().hex, chat_id=CHAT, title="List", tasks=["Task"]))
            assert denied.is_error


def test_pinned_native_payloads(tmp_path):
    """Parse synthetic constructors synchronously without a client session or credentials."""
    import platform
    import subprocess
    import sys
    from telegram_search_mcp.native_runtime import bundled_candidates
    if platform.system() == "Darwin" and platform.machine() == "x86_64":
        pytest.skip("Intel runtime is compiled by the installer")
    session = Session()
    session.message["interaction_info"] = {"reactions": {"can_get_added_reactions": True}}
    insights.engagement(session, insights.Engagement(**TARGET))
    insights.events(session, insights.Events(chat_id=CHAT))
    insights.newsfeed(session, insights.Feed())
    insights.counts(session, insights.Counts(chat_id=CHAT))
    insights.saved_history(session, insights.SavedHistory(topic_id=CHAT))
    session.saved_topics.page(session, insights.Page())
    file_speech.languages(session, file_speech.Languages(chat_id=CHAT))
    list_forum_topics(session, ListForumTopicsRequest(chat_id=CHAT, state="closed", icon_custom_emoji_id="999"))
    for name in ("poll", "all_mentions", "unread_poll_vote", "unread_reaction"):
        Navigation().messages(session, SearchRequest(chat_id=CHAT, media_type=name))
    for action, args in [("add", {"new_tasks": ["Verify"]}), ("complete", {"task_ids": [3]})]:
        _, payload = checklists._review(session, checklists.Change(
            **TARGET, operation_id=uuid.uuid4().hex, action=action, **args))
        session.calls.append(payload)
    session.calls.append({"@type": "sendMessage", "chat_id": CHAT, "input_message_content":
                          checklists.ChecklistDraft(title="Work", tasks=["Review"]).content()})
    session.calls.append({"@type": "recognizeSpeechInFile", "audio_file": {
        "@type": "inputFileLocal", "path": str(tmp_path / "synthetic.ogg")}, "recognition_id": "0"})
    payloads = [p for p in session.calls if p["@type"] != "getOption"]
    script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from telegram_search_mcp.native_runtime import verify
from telegram_search_mcp.tdjson import CtypesTdJsonTransport
verify(Path(sys.argv[2]))
td = CtypesTdJsonTransport(sys.argv[2], log_verbosity=0)
for payload in json.load(sys.stdin):
    result = td.execute(payload)
    assert result["@type"] == "error" and "can't be executed synchronously" in result["message"], (payload, result)
"""
    subprocess.run([sys.executable, "-I", "-c", script, str(Path(__file__).resolve().parents[1] / "src"),
                    str(bundled_candidates()[0])], input=json.dumps(payloads), text=True, timeout=30, check=True)


def test_confirmed_preview_preserves_quote_and_silent():
    from telegram_search_mcp.confirmed_send import preview
    from telegram_search_mcp.models import OutgoingResult
    draft = OutgoingResult(draft_id=uuid.uuid4().hex, status="prepared", chat_id=45, chat_title="Local",
                           text="Yes", file_name=None, file_size=None, file_sha256=None, message_id=None,
                           detail="prepared", reply_quote="Where?", reply_to_message_id=MID, silent=True)
    body = preview(draft, "Message", False)["body"]
    assert "Quote: Where?" in body and "Silent delivery" in body
