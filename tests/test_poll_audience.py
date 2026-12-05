"""Poll audience reads through the native contract and the public MCP tool."""
from copy import deepcopy

import pytest
from mcp import Client

from telegram_search_mcp.poll_audience import PollRequest, get_poll
from telegram_search_mcp.server import create_server
from telegram_search_mcp.service_client import SharedTelegramBackend
from telegram_search_mcp.tdjson import TdlibError
from test_read_service_regressions import private_paths
from test_service import ThreadBackend, running

TARGET = {"chat_id": -42, "message_id": 1048576}


def user(user_id):
    return {"@type": "messageSenderUser", "user_id": user_id}


def member(sender, status="Member", **fields):
    return {"member_id": sender, "status": {"@type": "chatMemberStatus" + status, **fields}}


class Session:
    def __init__(self):
        self.calls = []
        self.chat_type = {"@type": "chatTypeSupergroup", "supergroup_id": 42, "is_channel": False}
        self.poll = {
            "id": "9007199254740993",
            "question": {"text": "Which options?"},
            "type": {"@type": "pollTypeRegular"},
            "is_anonymous": False,
            "can_get_voters": True,
            "can_see_results": True,
            "allows_multiple_answers": True,
            "is_closed": False,
            "total_voter_count": 3,
            "options": [
                {"id": opaque, "text": {"text": f"Option {index}"}, "voter_count": count}
                for index, (opaque, count) in enumerate([("a", 3), ("c", 1), ("f", 0)])
            ],
        }
        self.poll_recheck = None
        self.votes = {0: [user(1), user(2), user(3)], 1: [user(2)], 2: []}
        self.members = [member(user(i)) for i in [2, 4]] + [
            member(user(1), "Creator", is_member=True),
            member(user(5), "Restricted", is_member=True),
        ]
        self.member_count = len(self.members)
        self.hidden = False
        self.can_get_members = True
        self.can_get_page = True
        self.unavailable_profile = None

    def get_chat(self, chat_id):
        assert chat_id == TARGET["chat_id"]
        return {"id": chat_id, "type": self.chat_type}

    def request(self, payload):
        self.calls.append(payload)
        kind = payload["@type"]
        if kind == "getMessage":
            assert {k: payload[k] for k in TARGET} == TARGET
            poll = deepcopy(self.poll)
            if self.poll_recheck is not None and sum(c["@type"] == kind for c in self.calls) == 2:
                self.poll_recheck(poll)
            return {"@type": "message", **TARGET, "id": TARGET["message_id"],
                    "content": {"@type": "messagePoll", "poll": poll}}
        if kind == "getPollVoters":
            assert payload["limit"] == 50
            voters = self.votes[payload["option_id"]]
            offset = payload["offset"]
            return {"@type": "pollVoters", "total_count": len(voters) if offset < len(voters) else 0,
                    "voters": [{"@type": "pollVoter", "voter_id": v, "date": 0} for v in voters[offset:offset+1]]}
        if kind == "getSupergroupFullInfo":
            return {"member_count": self.member_count, "has_hidden_members": self.hidden,
                    "can_get_members": self.can_get_members}
        if kind == "getSupergroupMembers":
            if not self.can_get_page:
                raise TdlibError({"code": 403, "message": "Test rights failure"})
            offset = payload["offset"]
            return {"total_count": self.member_count, "members": self.members[offset:offset+1]}
        if kind == "getBasicGroup":
            return {"is_active": True, "member_count": self.member_count}
        if kind == "getBasicGroupFullInfo":
            return {"members": self.members}
        if kind == "getUser":
            user_id = payload["user_id"]
            if user_id == self.unavailable_profile:
                raise TdlibError({"code": 400, "message": "Test unavailable profile"})
            assert user_id in (1, 2, 3, 4, 5)
            return {"@type": "user", "id": user_id, "first_name": "Same", "last_name": "Name",
                    "phone_number": "private",
                    "usernames": {"active_usernames": ["one_public", "alt_public"] if user_id == 4 else [],
                                  "disabled_usernames": ["disabled"], "editable_username": "inactive"}}
        raise AssertionError(payload)

    def read(self):
        return get_poll(self, PollRequest(**TARGET, view="nonvoters"))


def test_short_pages_multiple_answers_former_member_and_username_only_output():
    session = Session()
    result = session.read()
    assert result["complete"] is result["voters_complete"] is result["members_complete"] is True
    assert result["poll"]["question"]["value"] == "Which options?"
    assert result["poll"]["allows_multiple_answers"] is True
    assert [option["voters_read"] for option in result["poll"]["options"]] == [3, 1, 0]
    assert result["unique_voters_read"] == 3
    assert result["user_members_read"] == result["reported_member_count"] == 4
    assert result["with_public_username_count"] == 1
    assert [row["user_id"] for row in result["candidates"]] == [4, 5]
    assert [row["display_name"]["value"] for row in result["candidates"]] == ["Same Name", "Same Name"]
    assert [row["public_usernames"] for row in result["candidates"]] == [["@one_public", "@alt_public"], []]
    assert "private" not in repr(result) and "disabled" not in repr(result) and "inactive" not in repr(result)
    assert [(p["option_id"], p["offset"]) for p in session.calls if p["@type"] == "getPollVoters"] == [
        (0, 0), (0, 1), (0, 2), (0, 3), (1, 0), (1, 1), (2, 0),
    ]
    assert [p["offset"] for p in session.calls if p["@type"] == "getSupergroupMembers"] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("flag, value, reason", [
    ("is_anonymous", True, "anonymous_poll"),
    ("can_get_voters", False, "voters_unavailable"),
])
def test_unavailable_voters_do_not_read_members_or_infer_nonvoters(flag, value, reason):
    session = Session()
    session.poll[flag] = value
    result = session.read()
    assert result["incomplete_reasons"] == [reason]
    assert result["complete"] is result["voters_complete"] is False
    assert result["members_complete"] is None
    assert result["candidates"] == []
    assert [p["@type"] for p in session.calls] == ["getMessage"]


@pytest.mark.parametrize("votes", [[user(1), user(2)], [user(1), user(2), user(2)]])
def test_early_end_or_duplicate_ids_in_same_option_cannot_prove_absence(votes):
    session = Session()
    session.votes[0] = votes
    result = session.read()
    assert result["incomplete_reasons"] == ["voter_coverage_mismatch"]
    assert result["candidates"] == []
    assert not result["voters_complete"]


def test_voter_union_must_match_reported_total():
    session = Session()
    session.poll["total_voter_count"] += 1
    result = session.read()
    assert result["incomplete_reasons"] == ["voter_coverage_mismatch"]
    assert result["candidates"] == []


def test_changed_poll_after_member_read_does_not_read_profiles():
    session = Session()
    session.poll_recheck = lambda poll: poll["options"].reverse()
    result = session.read()
    assert result["incomplete_reasons"] == ["poll_changed"]
    assert result["voters_complete"] is False
    assert result["candidates"] == []
    assert all(call["@type"] != "getUser" for call in session.calls)


@pytest.mark.parametrize("hidden, allowed, page_allowed, missing, reason", [
    (True, True, True, 0, "members_hidden"),
    (False, False, True, 0, "members_unavailable"),
    (False, True, False, 0, "member_read_failed"),
    (False, True, True, 3, "member_coverage_mismatch"),
])
def test_limited_roster_marks_the_whole_result_partial(hidden, allowed, page_allowed, missing, reason):
    session = Session()
    session.hidden = hidden
    session.can_get_members = allowed
    session.can_get_page = page_allowed
    session.member_count += missing
    result = session.read()
    assert result["incomplete_reasons"] == [reason]
    assert result["complete"] is result["members_complete"] is False
    assert result["voters_complete"] is True
    assert [row["user_id"] for row in result["candidates"]] == ([4, 5] if allowed and page_allowed else [])


def test_pagination_limits_are_explicit(monkeypatch):
    session = Session()
    monkeypatch.setattr("telegram_search_mcp.poll_audience.MAX_MEMBER_PAGES", 2)
    result = session.read()
    assert result["incomplete_reasons"] == ["member_page_limit"]
    assert [row["user_id"] for row in result["candidates"]] == [4]
    monkeypatch.setattr("telegram_search_mcp.poll_audience.MAX_VOTER_PAGES_PER_OPTION", 2)
    result = session.read()
    assert result["incomplete_reasons"] == ["voter_page_limit"]
    assert result["candidates"] == []


def test_basic_group_with_unavailable_profile_retains_candidate_id():
    session = Session()
    session.chat_type = {"@type": "chatTypeBasicGroup", "basic_group_id": 42}
    session.unavailable_profile = 5
    result = session.read()
    assert result["incomplete_reasons"] == ["profiles_unavailable"]
    assert result["profiles_unavailable_count"] == 1
    assert result["members_complete"] is True
    assert result["candidates"][1] == {
        "user_id": 5, "display_name": None, "profile_available": False, "public_usernames": []}
    assert [p["@type"] for p in session.calls if "Group" in p["@type"]] == [
        "getBasicGroup", "getBasicGroupFullInfo",
    ]


def test_vote_as_chat_cannot_be_attributed_to_an_underlying_user():
    session = Session()
    chat = {"@type": "messageSenderChat", "chat_id": -77}
    session.votes[0][-1] = chat
    result = session.read()
    assert result["complete"] is False
    assert result["voters_complete"] is True
    assert result["unique_voters_read"] == 3
    assert result["chat_voters_read"] == 1
    assert result["incomplete_reasons"] == ["chat_voter_identity_unavailable"]
    assert result["candidates"] == []


def test_broadcast_channel_is_rejected_before_fetching_poll():
    session = Session()
    session.chat_type["is_channel"] = True
    with pytest.raises(ValueError, match="only for accessible Telegram groups"):
        session.read()
    assert not session.calls


@pytest.mark.asyncio
async def test_poll_tool_discovery_validation_and_shared_service_dispatch(private_paths):
    class Backend(ThreadBackend):
        async def get_poll(self, **params):
            self.calls.append(params)
            return get_poll(Session(), PollRequest(**params))

    async with running(private_paths, Backend()) as (_, backend):
        shared = SharedTelegramBackend(paths=private_paths, autostart=False)
        async with Client(create_server(shared, enable_sending=False)) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            name = "telegram_get_poll"
            assert "telegram_get_poll_nonvoters" not in tools
            assert tools[name].annotations.read_only_hint
            assert "telegram_set_chat_draft" not in tools
            for view in ("summary", "voters", "nonvoters"):
                result = await client.call_tool(name, {**TARGET, "view": view})
                assert not result.is_error
                assert result.structured_content["complete"]
                assert result.structured_content["view"] == view
            invalid = await client.call_tool(name, {**TARGET, "message_id": 0})
            assert invalid.is_error
        assert backend.calls == [{**TARGET, "view": view, "option_index": None}
                                 for view in ("summary", "voters", "nonvoters")]
