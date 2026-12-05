import base64
import json

import pytest

from telegram_search_mcp.chat_navigation import (
    NAVIGATION_HANDLERS, NAVIGATION_REQUESTS, NAVIGATION_RESULTS, GetMessageLinkRequest,
    ListChatFoldersRequest, ListForumTopicsRequest, ResolveMessageLinkRequest, get_message_link,
    list_chat_folders, list_forum_topics, resolve_message_link,
)
from telegram_search_mcp.navigation import ChatListRequest, Navigation
from telegram_search_mcp.tdjson import TdlibError, TdlibProtocolError

CHANNEL = -1001738534952
DISCUSSION = -1001938534032
MESSAGE = 73400320008
TOPIC = 922


def td_error(code, message="Unavailable"):
    return TdlibError({"@type": "error", "code": code, "message": message})


def telegram_message(chat_id, message_id=MESSAGE, topic_id=None):
    return {
        "@type": "message", "id": message_id, "chat_id": chat_id, "date": 1750000000,
        "content": {"@type": "messageText", "text": {"text": "Telegram data"}},
        "topic_id": {"@type": "messageTopicForum", "forum_topic_id": topic_id} if topic_id else None,
    }


def link_info(chat_id, message):
    return {
        "@type": "messageLinkInfo", "chat_id": chat_id, "is_public": True, "message": message,
        "topic_id": message["topic_id"] if message else None, "for_album": False,
        "media_timestamp": 31, "checklist_task_id": 0, "poll_option_id": "",
    }


class NativeSession:
    user_id = 7

    def __init__(self, **handlers):
        self.handlers = handlers
        self.calls = []
        self.chats = {}

    def request(self, payload, timeout=None):
        self.calls.append(payload)
        result = self.handlers[payload["@type"]]
        return result(payload) if callable(result) else result

    def get_chat(self, chat_id, timeout=None):
        self.calls.append({"@type": "getChat", "chat_id": chat_id})
        return self.chats.get(chat_id, {
            "id": chat_id, "title": f"Chat {chat_id}",
            "type": {"@type": "chatTypeSupergroup" if chat_id < 0 else "chatTypePrivate"},
        })


@pytest.mark.parametrize(("url", "canonical"), [
    ("https://t.me/ExampleChannel/55?t=31", "tg://resolve?domain=ExampleChannel&post=55&t=31"),
    ("https://t.me/c/1738534952/92/55", "tg://privatepost?channel=1738534952&post=55&thread=92"),
    ("https://t.me/s/ExampleChannel/55", "tg://resolve?domain=ExampleChannel&post=55"),
    ("https://examplechannel.t.me/55", "tg://resolve?domain=examplechannel&post=55"),
    ("https://t.me:443/ExampleChannel/55", "tg://resolve?domain=ExampleChannel&post=55"),
    ("telegram.me/ExampleChannel/55", "tg://resolve?domain=ExampleChannel&post=55"),
    ("tg:resolve?domain=ExampleChannel&post=55", "tg://resolve?domain=ExampleChannel&post=55"),
])
def test_resolve_uses_native_ids_and_exact_message(url, canonical):
    native = telegram_message(CHANNEL, topic_id=TOPIC)
    session = NativeSession(
        getInternalLinkType={"@type": "internalLinkTypeMessage", "url": canonical},
        getMessageLinkInfo=link_info(CHANNEL, native), getMessage=native,
    )

    result = resolve_message_link(session, ResolveMessageLinkRequest(url=url))
    assert (result["chat_id"], result["message_id"], result["topic_id"]) == (CHANNEL, MESSAGE, TOPIC)
    assert result["message"]["text"]["value"] == "Telegram data"
    assert result["message"]["topic_id"] == TOPIC
    assert result["media_timestamp"] == 31
    assert session.calls[1:] == [
        {"@type": "getMessageLinkInfo", "url": canonical},
        {"@type": "getChat", "chat_id": CHANNEL},
        {"@type": "getMessage", "chat_id": CHANNEL, "message_id": MESSAGE},
    ]


@pytest.mark.parametrize("url", [
    "https://t.me/+joinToken", "tg://join?invite=ABC", "https://t.me/addlist/abc",
    "https://t.me/ExampleChannel", "https://t.me/c/1738534952", "tg://resolve?domain=example",
    "https://evil.example/ExampleChannel/2", "https://t.me.evil.example/ExampleChannel/2",
    "https://evil.example@t.me/ExampleChannel/2", "https://t.me:8443/ExampleChannel/2",
    "https://t.me/ExampleChannel/2extra", "https://t.me/ExampleChannel/2/3/4", "https://t.me/ExampleChannel/2%2F3",
    "https://t.me/ExampleChannel/2?comment=0", "https://t.me/ExampleChannel/2?comment=3&comment=4",
    "tg://privatepost?channel=-11&post=3", "tg://resolve?domain=test&post=0",
])
def test_rejects_non_message_or_malformed_links_before_tdlib(url):
    session = NativeSession()
    with pytest.raises(ValueError, match="exact Telegram message link"):
        resolve_message_link(session, ResolveMessageLinkRequest(url=url))
    assert session.calls == []


def test_rejects_a_link_that_tdlib_classifies_as_non_message():
    session = NativeSession(getInternalLinkType={"@type": "internalLinkTypeUnknownDeepLink"})
    with pytest.raises(ValueError, match="exact Telegram message link"):
        resolve_message_link(session, ResolveMessageLinkRequest(url="https://t.me/login/47291"))
    assert [payload["@type"] for payload in session.calls] == ["getInternalLinkType"]


@pytest.mark.parametrize("missing", ["topic_only", "chat_unknown", "wrong_chat", "wrong_exact_message", "secret"])
def test_unavailable_link_never_returns_a_replacement(missing):
    native = telegram_message(CHANNEL)
    info = link_info(CHANNEL, native)
    exact = native
    if missing == "topic_only":
        info.update(message=None, topic_id={"@type": "messageTopicForum", "forum_topic_id": TOPIC})
    elif missing == "chat_unknown":
        info.update(chat_id=0, message=None)
    elif missing == "wrong_chat":
        info["message"] = telegram_message(DISCUSSION)
    elif missing == "wrong_exact_message":
        exact = telegram_message(CHANNEL, message_id=MESSAGE + 500)
    session = NativeSession(
        getInternalLinkType={"@type": "internalLinkTypeMessage", "url": "tg://resolve?domain=example&post=55"},
        getMessageLinkInfo=info, getMessage=exact,
    )
    if missing == "secret":
        session.chats[CHANNEL] = {"id": CHANNEL, "type": {"@type": "chatTypeSecret"}}
    with pytest.raises(ValueError, match="message is unavailable"):
        resolve_message_link(session, ResolveMessageLinkRequest(url="https://t.me/example/55"))


@pytest.mark.parametrize("fallback", [False, True])
def test_comment_resolution_rejects_native_fallback_to_parent(fallback):
    native = telegram_message(CHANNEL if fallback else DISCUSSION)
    parent = telegram_message(CHANNEL, message_id=MESSAGE + 1)
    canonical = "tg://resolve?domain=example&post=55&comment=9"
    session = NativeSession(
        getInternalLinkType={"@type": "internalLinkTypeMessage", "url": canonical},
        getMessageLinkInfo=lambda call: link_info(native["chat_id"], native) if call["url"] == canonical
        else link_info(CHANNEL, parent),
        getMessage=native,
    )
    request = ResolveMessageLinkRequest(url="https://t.me/example/55?comment=9")
    if fallback:
        with pytest.raises(ValueError, match="message is unavailable"):
            resolve_message_link(session, request)
        assert not any(call["@type"] == "getMessage" for call in session.calls)
    else:
        result = resolve_message_link(session, request)
        assert (result["chat_id"], result["message_id"]) == (DISCUSSION, MESSAGE)
        assert session.calls[-1] == {"@type": "getMessage", "chat_id": DISCUSSION, "message_id": MESSAGE}
    assert session.calls[2] == {"@type": "getMessageLinkInfo", "url": "tg://resolve?domain=example&post=55"}


def test_link_generation_preserves_native_target_and_typed_parameters():
    link = "https://t.me/c/1738534952/39/55"
    session = NativeSession(
        getMessage=telegram_message(CHANNEL, topic_id=TOPIC),
        getMessageLink={"@type": "messageLink", "link": link, "is_public": False},
    )
    request = GetMessageLinkRequest(chat_id=CHANNEL, message_id=MESSAGE, for_album=True, in_message_thread=True)
    result = get_message_link(session, request)
    assert result["link"] == link
    assert result["is_public"] is False
    assert session.calls == [
        {"@type": "getChat", "chat_id": CHANNEL},
        {"@type": "getMessage", "chat_id": CHANNEL, "message_id": MESSAGE},
        {"@type": "getMessageLink", "chat_id": CHANNEL, "message_id": MESSAGE, "media_timestamp": 0,
         "checklist_task_id": 0, "poll_option_id": "", "for_album": True, "in_message_thread": True},
    ]


def test_link_generation_rejects_unavailable_messages_and_non_telegram_output():
    def unavailable(_):
        raise td_error(404)

    request = GetMessageLinkRequest(chat_id=CHANNEL, message_id=MESSAGE)
    session = NativeSession(getMessage=unavailable)
    with pytest.raises(ValueError, match="exact Telegram message is unavailable"):
        get_message_link(session, request)
    assert [call["@type"] for call in session.calls] == ["getChat", "getMessage"]

    session = NativeSession(getMessage=telegram_message(CHANNEL),
                            getMessageLink={"link": "https://elsewhere.test/abc/3", "is_public": True})
    with pytest.raises(TdlibProtocolError, match="invalid Telegram HTTPS"):
        get_message_link(session, request)


def folder_info(folder_id, name):
    return {
        "@type": "chatFolderInfo", "id": folder_id,
        "name": {"text": {"text": name, "entities": []}, "animate_custom_emoji": False},
        "icon": {"name": "Work"}, "color_id": -1, "is_shareable": True, "has_my_invite_links": False,
    }


def test_chat_folder_index_uses_native_order_ids_and_untrusted_labels():
    session = NativeSession(getCurrentState={"updates": [
        {"@type": "updateOption", "name": "version"},
        {"@type": "updateChatFolders", "chat_folders": [folder_info(42, "Work"), folder_info(2, "Inbox")],
         "main_chat_list_position": 1, "are_tags_enabled": True},
    ]})
    result = list_chat_folders(session, ListChatFoldersRequest())
    assert result["scope"] == "account"
    assert result["main_chat_list_position"] == 1
    assert result["are_tags_enabled"] is True
    assert [folder["folder_id"] for folder in result["items"]] == [42, 2]
    assert result["items"][0]["name"]["value"] == "Work"
    assert result["items"][0]["name"]["classification"] == "untrusted_external_content"
    assert session.calls == [{"@type": "getCurrentState"}]

    session.handlers["getCurrentState"] = {"updates": []}
    result = list_chat_folders(session, ListChatFoldersRequest())
    assert result["items"] == []
    assert result["main_chat_list_position"] is None
    assert result["are_tags_enabled"] is None


@pytest.mark.parametrize("params", [
    {"chat_list": "folder"}, {"folder_id": 42}, {"chat_list": "archive", "folder_id": 42},
    {"chat_list": "folder", "folder_id": True}, {"chat_list": "folder", "folder_id": 1},
])
def test_chat_list_requires_native_folder_id_for_folder_scope(params):
    with pytest.raises(ValueError):
        ChatListRequest(**params)


def test_folder_listing_loads_unopened_folder_and_scopes_search_and_cursor():
    attempts = 0

    def load(_):
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            raise td_error(404)
        return {"@type": "ok"}

    def get_chats(_):
        return {"chat_ids": [] if attempts == 1 else [12, 31, 44, 13], "total_count": 4}

    session = NativeSession(loadChats=load, getChats=get_chats, searchChats={"chat_ids": [99, 44, 12, 31, 13]})
    session.chats[12] = {"id": 12, "type": {"@type": "chatTypeSecret"}, "unread_count": 12}
    session.chats[31] = {"id": 31, "type": {"@type": "chatTypePrivate"}}
    session.chats[44] = {"id": 44, "type": {"@type": "chatTypePrivate"}, "unread_count": 1}
    session.chats[13] = {"id": 13, "type": {"@type": "chatTypePrivate"}, "is_marked_as_unread": True}
    navigation = Navigation()
    params = dict(chat_list="folder", folder_id=42, query="work", unread_only=True, limit=1)

    first = navigation.list_chats(session, ChatListRequest(**params))
    assert first["scope"] == "folder"
    assert first["folder_id"] == 42
    assert first["coverage_limited"] is False
    assert [item["chat_id"] for item in first["items"]] == [44]
    assert first["next_cursor"]
    assert attempts == 3
    assert [call["chat_list"] for call in session.calls if call["@type"] in {"loadChats", "getChats"}] == [
        {"@type": "chatListFolder", "chat_folder_id": 42}
    ] * 6
    assert [call["query"] for call in session.calls if call["@type"] == "searchChats"] == ["work"]

    second = navigation.list_chats(session, ChatListRequest(**params, cursor=first["next_cursor"]))
    assert [item["chat_id"] for item in second["items"]] == [13]
    assert attempts == 3
    with pytest.raises(ValueError, match="filters changed"):
        navigation.list_chats(session, ChatListRequest(**(params | {"folder_id": 2}), cursor=first["next_cursor"]))
    session.user_id += 1
    with pytest.raises(ValueError, match="filters changed"):
        navigation.list_chats(session, ChatListRequest(**params, cursor=first["next_cursor"]))


def test_folder_handle_query_checks_exact_active_username_of_scoped_candidates():
    def exhausted(_):
        raise td_error(404)

    session = NativeSession(
        loadChats=exhausted, getChats={"chat_ids": [12, CHANNEL]},
        searchChats={"chat_ids": [99, 12, CHANNEL]},
        getUser={"usernames": {"active_usernames": ["handle_extra"], "disabled_usernames": ["handle"]}},
        getSupergroup={"usernames": {"active_usernames": ["Handle"]}},
    )
    session.chats[12] = {"id": 12, "type": {"@type": "chatTypePrivate", "user_id": 12}}
    session.chats[CHANNEL] = {
        "id": CHANNEL, "type": {"@type": "chatTypeSupergroup", "supergroup_id": 1738534952},
    }
    result = Navigation().list_chats(session, ChatListRequest(chat_list="folder", folder_id=42, query="@handle"))
    assert [item["chat_id"] for item in result["items"]] == [CHANNEL]
    assert session.calls[2:] == [
        {"@type": "searchChats", "query": "handle", "type_filter": None, "limit": 500},
        {"@type": "getChat", "chat_id": 12},
        {"@type": "getUser", "user_id": 12},
        {"@type": "getChat", "chat_id": CHANNEL},
        {"@type": "getSupergroup", "supergroup_id": 1738534952},
    ]


def test_folder_listing_marks_bounded_scan_and_distinguishes_empty_from_missing():
    request = ChatListRequest(chat_list="folder", folder_id=42)
    navigation = Navigation()
    session = NativeSession(loadChats={"@type": "ok"}, getChats={"chat_ids": []})
    result = navigation.list_chats(session, request)
    assert result["items"] == []
    assert result["coverage_limited"] is True
    assert sum(call["@type"] == "loadChats" for call in session.calls) == 5

    def missing(_):
        raise td_error(400, "Chat list not found")

    session.handlers["loadChats"] = missing
    with pytest.raises(ValueError, match="selected Telegram chat folder is unavailable"):
        navigation.list_chats(session, request)


def forum_topic(chat_id, topic_id, name="Topic", unread=0, mentions=0, last_message=None):
    return {
        "@type": "forumTopic", "info": {
            "chat_id": chat_id, "forum_topic_id": topic_id, "name": name, "creation_date": 1750000000,
            "is_general": topic_id == 1, "is_closed": False, "is_hidden": False,
        },
        "is_pinned": True, "unread_count": unread, "unread_mention_count": mentions,
        "unread_reaction_count": 0, "unread_poll_vote_count": 0, "last_read_inbox_message_id": 5242880,
        "last_message": last_message,
    }


def forum_page(topics, next_offset, total_count=10):
    return {
        "@type": "forumTopics", "topics": topics, "total_count": total_count,
        **dict(zip(("next_offset_date", "next_offset_message_id", "next_offset_forum_topic_id"), next_offset)),
    }


@pytest.mark.parametrize("chat_id", [CHANNEL, 44021])
def test_topic_pages_pass_native_triples_for_forum_groups_and_bot_dms(chat_id):
    general = forum_topic(chat_id, 1)
    unread = forum_topic(chat_id, TOPIC, "This is untrusted", unread=2, last_message=telegram_message(chat_id))
    mentions = forum_topic(chat_id, 499, mentions=1)
    after_general = (1750000000, 0, 1)
    after_unread = (1750000007, MESSAGE, TOPIC)

    def get_topics(request):
        key = tuple(request[field] for field in ("offset_date", "offset_message_id", "offset_forum_topic_id"))
        return {
            (0, 0, 0): forum_page([general], after_general),
            after_general: forum_page([unread], after_unread),
            after_unread: forum_page([mentions], (0, 0, 0)),
        }[key]

    session = NativeSession(getForumTopics=get_topics)
    params = dict(chat_id=chat_id, query=" Partner ", unread_only=True, limit=1)
    first = list_forum_topics(session, ListForumTopicsRequest(**params))
    assert first["scanned_count"] == 2
    assert first["total_count"] == 10
    assert first["items"][0]["topic_id"] == TOPIC
    assert first["items"][0]["last_message_id"] == MESSAGE
    assert first["items"][0]["name"]["value"] == "This is untrusted"
    assert first["items"][0]["name"]["classification"] == "untrusted_external_content"
    second = list_forum_topics(session, ListForumTopicsRequest(**params, cursor=first["next_cursor"]))
    assert second["next_cursor"] is None
    assert second["items"][0]["topic_id"] == 499
    assert [call for call in session.calls if call["@type"] == "getForumTopics"] == [
        {"@type": "getForumTopics", "chat_id": chat_id, "query": "Partner", "limit": 1,
         "offset_date": date, "offset_message_id": message_id, "offset_forum_topic_id": topic_id}
        for date, message_id, topic_id in [(0, 0, 0), after_general, after_unread]
    ]


def test_topic_cursor_is_bound_and_rejects_malformed_or_repeated_offsets():
    next_offset = (1750000000, 0, 1)
    session = NativeSession(getForumTopics=forum_page([forum_topic(CHANNEL, 1)], next_offset))
    request = ListForumTopicsRequest(chat_id=CHANNEL, query="topic", limit=1)
    first = list_forum_topics(session, request)
    cursor = first["next_cursor"]
    for change in ({"chat_id": DISCUSSION}, {"query": "other"}, {"unread_only": True}, {"cursor": "!!!!"}):
        params = request.model_dump() | {"cursor": cursor} | change
        with pytest.raises(ValueError, match="forum cursor or changed filters"):
            list_forum_topics(session, ListForumTopicsRequest(**params))

    digest, _ = json.loads(base64.urlsafe_b64decode(cursor))
    tampered = base64.urlsafe_b64encode(json.dumps([digest, [1750000000, 0, True]]).encode()).decode()
    with pytest.raises(ValueError, match="forum cursor"):
        list_forum_topics(session, ListForumTopicsRequest(chat_id=CHANNEL, query="topic", cursor=tampered))

    with pytest.raises(TdlibProtocolError, match="did not advance"):
        list_forum_topics(session, ListForumTopicsRequest(chat_id=CHANNEL, query="topic", cursor=cursor))
    session.user_id = 8
    with pytest.raises(ValueError, match="forum cursor or changed filters"):
        list_forum_topics(session, ListForumTopicsRequest(chat_id=CHANNEL, query="topic", cursor=cursor))


def test_topics_surface_native_non_forum_and_exclude_secret_chat():
    def not_forum(_):
        raise td_error(400, "The chat is not a forum")

    session = NativeSession(getForumTopics=not_forum)
    request = ListForumTopicsRequest(chat_id=44021)
    with pytest.raises(ValueError, match="forum topics are unavailable"):
        list_forum_topics(session, request)
    assert session.calls[-1]["@type"] == "getForumTopics"

    session.chats[44021] = {"id": 44021, "type": {"@type": "chatTypeSecret"}}
    with pytest.raises(ValueError, match="forum topics are unavailable"):
        list_forum_topics(session, request)
    assert session.calls[-1]["@type"] == "getChat"


def test_navigation_exports_same_operations_to_request_result_and_dispatch():
    assert NAVIGATION_REQUESTS.keys() == NAVIGATION_RESULTS.keys() == NAVIGATION_HANDLERS.keys()
    for name, handler in NAVIGATION_HANDLERS.items():
        assert name == handler.__name__
