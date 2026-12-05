"""Read the current group audience of a single, exact Telegram poll."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field

from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import ChatId, Id, Request, cloud_chat, text
from .tdjson import TdlibError

VOTER_PAGE_LIMIT = 50
MAX_VOTER_PAGES_PER_OPTION = 40
MEMBER_PAGE_LIMIT = 200
MAX_MEMBER_PAGES = 10

Reason = Literal[
    "anonymous_poll", "voters_unavailable", "voter_read_failed",
    "voter_coverage_mismatch", "voter_page_limit", "poll_changed",
    "poll_recheck_failed", "chat_voter_identity_unavailable", "members_unavailable", "members_hidden",
    "member_read_failed", "member_coverage_mismatch", "member_page_limit",
    "profiles_unavailable",
]
Sender = tuple[str, int]


class PollAudienceRequest(Request):
    chat_id: ChatId
    message_id: Id


class PollOption(OutputModel):
    option_index: int
    text: UntrustedText
    voter_count: int
    voters_read: int = 0


class PollDetails(OutputModel):
    question: UntrustedText
    type: Literal["pollTypeRegular", "pollTypeQuiz"]
    is_anonymous: bool
    can_get_voters: bool
    allows_multiple_answers: bool
    is_closed: bool
    total_voter_count: int
    options: list[PollOption]


class PollCandidate(OutputModel):
    user_id: int
    display_name: UntrustedText | None
    public_usernames: list[str] = Field(description="Active public @usernames from TDLib getUser.")
    profile_available: bool


class PollAudienceResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: int
    message_id: int
    poll: PollDetails
    complete: bool
    voters_complete: bool
    members_complete: bool | None = Field(description="Null when the group roster was not read.")
    incomplete_reasons: list[Reason]
    unique_voters_read: int
    chat_voters_read: int
    reported_member_count: int | None
    user_members_read: int
    candidates: list[PollCandidate] = Field(description=(
        "Observed current user members absent from the complete voter list. Empty when votes cannot be fully attributed to user IDs."
    ))
    with_public_username_count: int
    profiles_unavailable_count: int


def _read_poll(session, target: dict) -> dict:
    message = session.request({"@type": "getMessage", **target})
    content = message.get("content") or {}
    if (message.get("id") != target["message_id"] or message.get("chat_id") != target["chat_id"]
            or content.get("@type") != "messagePoll"):
        raise ValueError("The exact message in the selected chat is not an accessible poll")
    return content["poll"]


def _sender(value: dict) -> Sender | None:
    kind = value.get("@type")
    if kind == "messageSenderUser":
        identity = value.get("user_id")
        if type(identity) is int and 0 < identity < 2**53:
            return kind, identity
    if kind == "messageSenderChat":
        identity = value.get("chat_id")
        if type(identity) is int and -(2**53) < identity < 0:
            return kind, identity
    return None


def _read_option(session, target: dict, index: int, expected: int) -> tuple[set[Sender], Reason | None]:
    voters: set[Sender] = set()
    offset = 0
    consistent = True
    for _ in range(MAX_VOTER_PAGES_PER_OPTION):
        try:
            page = session.request({"@type": "getPollVoters", **target,
                                    "option_id": index, "offset": offset, "limit": VOTER_PAGE_LIMIT})
        except (TdlibError, TimeoutError):
            return voters, "voter_read_failed"
        rows = page["voters"]
        if not rows:
            # At the end, pinned TDLib can return total_count=0 with an empty page.
            if consistent and len(voters) == offset == expected and page["total_count"] in (0, expected):
                return voters, None
            return voters, "voter_coverage_mismatch"
        consistent &= page["total_count"] == expected
        voters.update(sender for row in rows if (sender := _sender(row.get("voter_id") or {})))
        offset += len(rows)
        if offset > expected:
            return voters, "voter_coverage_mismatch"
    return voters, "voter_page_limit"


def _poll_state(poll: dict) -> tuple:
    return (poll["id"], poll["is_anonymous"], poll["can_get_voters"], poll["is_closed"],
            poll["total_voter_count"], [(o["id"], o["voter_count"]) for o in poll["options"]])


def _current_sender(member: dict) -> Sender | None:
    status = member.get("status") or {}
    kind = status.get("@type")
    if (kind in {"chatMemberStatusMember", "chatMemberStatusAdministrator"}
            or (kind in {"chatMemberStatusCreator", "chatMemberStatusRestricted"} and status.get("is_member") is True)):
        return _sender(member.get("member_id") or {})
    return None


def _read_supergroup(session, group_id: int) -> tuple[set[Sender], int, list[Reason]]:
    reasons: list[Reason] = []
    members: set[Sender] = set()
    info = session.request({"@type": "getSupergroupFullInfo", "supergroup_id": group_id})
    expected = info["member_count"]
    if info["has_hidden_members"]:
        reasons.append("members_hidden")
    if not info["can_get_members"]:
        return members, expected, [*reasons, "members_unavailable"]

    offset = 0
    consistent = True
    for _ in range(MAX_MEMBER_PAGES):
        try:
            page = session.request({"@type": "getSupergroupMembers", "supergroup_id": group_id,
                                    "filter": {"@type": "supergroupMembersFilterRecent"},
                                    "offset": offset, "limit": MEMBER_PAGE_LIMIT})
        except (TdlibError, TimeoutError):
            return members, expected, [*reasons, "member_read_failed"]
        rows = page["members"]
        if not rows:
            if not consistent or len(members) != offset or offset != expected or page["total_count"] not in (0, expected):
                reasons.append("member_coverage_mismatch")
            return members, expected, reasons
        consistent &= page["total_count"] == expected
        members.update(sender for row in rows if (sender := _current_sender(row)))
        offset += len(rows)
    return members, expected, [*reasons, "member_page_limit"]


def _read_members(session, kind: dict) -> tuple[set[Sender], int | None, list[Reason]]:
    try:
        if kind["@type"] == "chatTypeSupergroup":
            return _read_supergroup(session, kind["supergroup_id"])
        target = {"basic_group_id": kind["basic_group_id"]}
        group = session.request({"@type": "getBasicGroup", **target})
        expected = group["member_count"]
        if not group["is_active"]:
            return set(), expected, ["members_unavailable"]
        info = session.request({"@type": "getBasicGroupFullInfo", **target})
    except (TdlibError, TimeoutError):
        return set(), None, ["member_read_failed"]
    rows = info["members"]
    members = {sender for row in rows if (sender := _current_sender(row))}
    reasons = ["member_coverage_mismatch"] if len(members) != len(rows) or len(members) != expected else []
    return members, expected, reasons


def _profiles(session, user_ids: list[int]) -> list[PollCandidate]:
    candidates = []
    stopped = False
    for user_id in user_ids:
        unavailable = PollCandidate(user_id=user_id, display_name=None, public_usernames=[], profile_available=False)
        if stopped:
            candidates.append(unavailable)
            continue
        try:
            user = session.request({"@type": "getUser", "user_id": user_id})
        except (TdlibError, TimeoutError) as exc:
            stopped = isinstance(exc, TimeoutError) or exc.code == 429
            candidates.append(unavailable)
            continue
        if (user.get("@type") != "user" or user.get("id") != user_id
                or user.get("type", {}).get("@type") == "userTypeUnknown"):
            candidates.append(unavailable)
            continue
        display_name = " ".join(part for part in (user["first_name"], user["last_name"]) if part)
        usernames = (user.get("usernames") or {}).get("active_usernames", [])
        candidates.append(PollCandidate(user_id=user_id, display_name=text(display_name, 256),
            public_usernames=["@" + name for name in usernames if re.fullmatch(r"[A-Za-z0-9_]{1,32}", name)],
            profile_available=True))
    return candidates


def get_poll_nonvoters(session, request: PollAudienceRequest) -> dict:
    target = request.model_dump()
    kind = cloud_chat(session, request.chat_id)["type"]
    if kind["@type"] not in {"chatTypeBasicGroup", "chatTypeSupergroup"} or kind.get("is_channel"):
        raise ValueError("Poll audience is available only for accessible Telegram groups")

    poll = _read_poll(session, target)
    options = [
        PollOption(option_index=index, text=text(option["text"]["text"]), voter_count=option["voter_count"])
        for index, option in enumerate(poll["options"])
    ]
    reasons: list[Reason] = []
    voters: set[Sender] = set()
    if poll["is_anonymous"]:
        reasons.append("anonymous_poll")
    elif not poll["can_get_voters"]:
        reasons.append("voters_unavailable")
    else:
        for option in options:
            read, reason = _read_option(session, target, option.option_index, option.voter_count)
            voters.update(read)
            option.voters_read = len(read)
            if reason:
                reasons.append(reason)
                break
        if not reasons and len(voters) != poll["total_voter_count"]:
            reasons.append("voter_coverage_mismatch")

    voters_complete = not reasons
    chat_voters = sum(kind == "messageSenderChat" for kind, _ in voters)
    if chat_voters:
        # A vote cast as a chat cannot be associated with an underlying group user.
        reasons.append("chat_voter_identity_unavailable")
    members_complete, reported_member_count = None, None
    user_members: set[Sender] = set()
    candidates: list[PollCandidate] = []
    if voters_complete and not chat_voters:
        members, reported_member_count, member_reasons = _read_members(session, kind)
        user_members = {sender for sender in members if sender[0] == "messageSenderUser"}
        members_complete = not member_reasons
        reasons.extend(member_reasons)
        try:
            if _poll_state(_read_poll(session, target)) != _poll_state(poll):
                reasons.append("poll_changed")
                voters_complete = False
        except (TdlibError, TimeoutError, ValueError):
            reasons.append("poll_recheck_failed")
            voters_complete = False
        if voters_complete:
            candidates = _profiles(session, sorted(user_id for _, user_id in user_members - voters))

    unresolved = sum(not candidate.profile_available for candidate in candidates)
    if unresolved:
        reasons.append("profiles_unavailable")
    return PollAudienceResult(**target, poll=PollDetails(
        question=text(poll["question"]["text"]), type=poll["type"]["@type"],
        is_anonymous=poll["is_anonymous"], can_get_voters=poll["can_get_voters"],
        allows_multiple_answers=poll["allows_multiple_answers"], is_closed=poll["is_closed"],
        total_voter_count=poll["total_voter_count"], options=options),
        complete=not reasons, voters_complete=voters_complete, members_complete=members_complete,
        incomplete_reasons=reasons, unique_voters_read=len(voters), chat_voters_read=chat_voters,
        reported_member_count=reported_member_count, user_members_read=len(user_members),
        candidates=candidates, with_public_username_count=sum(bool(c.public_usernames) for c in candidates),
        profiles_unavailable_count=unresolved).model_dump(mode="json")
