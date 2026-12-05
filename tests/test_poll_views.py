"""Reading one poll in each view through the same native contract."""
import pytest

from telegram_search_mcp.poll_audience import ListChatMembersRequest, PollRequest, get_poll, list_chat_members
from telegram_search_mcp.tdlib_backend import CursorError
from test_poll_audience import Session, TARGET, member, user


def read(session, view="summary"):
    return get_poll(session, PollRequest(**TARGET, view=view))


def test_summary_does_not_read_votes_members_or_profiles():
    session = Session()
    session.poll["is_anonymous"] = True
    session.poll["can_get_voters"] = False
    session.poll["can_see_results"] = False
    result = read(session)
    assert result["view"] == "summary" and result["complete"]
    assert result["poll"]["is_anonymous"] and result["poll"]["total_voter_count"] is None
    assert all(o["voter_count"] is None and o["voters_read"] is None for o in result["poll"]["options"])
    assert result["voters"] is result["candidates"] is result["voters_complete"] is None
    assert [call["@type"] for call in session.calls] == ["getMessage"]


def test_voters_has_one_row_per_identity_with_all_choices_and_no_member_reads():
    session = Session()
    session.chat_type["is_channel"] = True
    result = read(session, "voters")
    assert result["complete"] is result["voters_complete"] is True
    assert result["members_complete"] is result["candidates"] is None
    assert result["unique_voters_read"] == 3
    assert [(row["sender_type"], row["sender_id"], row["option_indices"]) for row in result["voters"]] == [
        ("user", 1, [0]), ("user", 2, [0, 1]), ("user", 3, [0]),
    ]
    assert [option["option_id"] for option in result["poll"]["options"]] == ["a", "c", "f"]
    assert [option["voters_read"] for option in result["poll"]["options"]] == [3, 1, 0]
    assert {p["@type"] for p in session.calls} == {"getMessage", "getPollVoters", "getUser"}


def test_chat_vote_keeps_native_chat_identity_in_voters_view():
    session = Session()
    session.votes[0][-1] = {"@type": "messageSenderChat", "chat_id": -77}
    result = read(session, "voters")
    assert result["complete"] and result["chat_voters_read"] == 1
    assert result["voters"][0] == {"sender_type": "chat", "sender_id": -77, "option_indices": [0],
        "display_name": None, "public_usernames": [], "profile_available": None}


def test_incomplete_votes_can_be_reported_with_coverage_flag():
    session = Session()
    session.votes[0] = [user(1)]
    result = read(session, "voters")
    assert result["complete"] is result["voters_complete"] is False
    assert result["incomplete_reasons"] == ["voter_coverage_mismatch"]
    assert [row["sender_id"] for row in result["voters"]] == [1]
    assert [option["voters_read"] for option in result["poll"]["options"]] == [1, None, None]


@pytest.mark.parametrize("view", ["voters", "nonvoters"])
def test_changed_poll_withholds_voter_rows(view):
    session = Session()
    session.poll_recheck = lambda poll: poll["options"].reverse()
    result = read(session, view)
    assert result["voters_complete"] is False
    assert result["incomplete_reasons"] == ["poll_changed"]
    assert result["voters" if view == "voters" else "candidates"] == []
    assert all(p["@type"] != "getUser" for p in session.calls)


def test_voter_output_cap_does_not_change_scanned_totals(monkeypatch):
    session = Session()
    monkeypatch.setattr("telegram_search_mcp.poll_audience.MAX_VOTERS_RETURNED", 2)
    result = read(session, "voters")
    assert result["complete"] is False
    assert result["incomplete_reasons"] == ["voter_result_limit"]
    assert result["voters_complete"] is True
    assert result["unique_voters_read"] == 3
    assert len(result["voters"]) == 2
    assert [option["voters_read"] for option in result["poll"]["options"]] == [3, 1, 0]


def test_option_filter_preserves_the_voters_full_choices():
    session = Session()
    result = get_poll(session, PollRequest(**TARGET, view="voters", option_index=1))
    assert result["complete"] is True
    assert result["option_index"] == 1
    assert result["unique_voters_read"] == 3
    assert [(row["sender_id"], row["option_indices"]) for row in result["voters"]] == [(2, [0, 1])]
    assert result["public_usernames_for_copy"] == ""
    assert get_poll(Session(), PollRequest(**TARGET, view="nonvoters"))["public_usernames_for_copy"] == "@one_public"
    with pytest.raises(ValueError, match="only be selected"):
        PollRequest(**TARGET, view="summary", option_index=0)
    with pytest.raises(ValueError, match="does not exist"):
        get_poll(session, PollRequest(**TARGET, view="voters", option_index=100))


def test_current_group_member_pages_copy_only_primary_public_handles():
    session = Session()
    session.user_id = 99
    first = list_chat_members(session, ListChatMembersRequest(chat_id=TARGET["chat_id"], limit=2))
    assert first["complete"] and first["members_complete"]
    assert first["reported_member_count"] == first["user_members_read"] == 4
    assert [row["user_id"] for row in first["members"]] == [1, 2]
    assert first["public_usernames_for_copy"] == ""
    assert [call["user_id"] for call in session.calls if call["@type"] == "getUser"] == [1, 2]
    follow = ListChatMembersRequest(chat_id=TARGET["chat_id"], limit=2, cursor=first["next_cursor"])
    last = list_chat_members(session, follow)
    assert [row["user_id"] for row in last["members"]] == [4, 5]
    assert last["public_usernames_for_copy"] == "@one_public"
    assert last["next_cursor"] is None
    other = Session()
    other.user_id = 100
    with pytest.raises(CursorError):
        list_chat_members(other, follow)
    session.members[-1] = member(user(3))
    with pytest.raises(CursorError):
        list_chat_members(session, follow)


def test_group_members_can_report_partial_coverage_and_no_matching_usernames():
    session = Session()
    session.user_id = 99
    session.hidden = True
    session.can_get_members = False
    result = list_chat_members(session, ListChatMembersRequest(chat_id=TARGET["chat_id"]))
    assert result["complete"] is result["members_complete"] is False
    assert result["incomplete_reasons"] == ["members_hidden", "members_unavailable"]
    assert result["members"] == [] and result["public_usernames_for_copy"] == ""
    assert result["next_cursor"] is None
