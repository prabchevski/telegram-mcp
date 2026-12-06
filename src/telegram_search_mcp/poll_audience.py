"""Read an exact Telegram poll, its votes, or its current group nonvoters."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from .models import OutputModel, TrustBoundary, UntrustedText
from .navigation import ChatId, Id, Request, cloud_chat, cursor_at, cursor_position, fingerprint, text
from .tdjson import TdlibError

VOTER_PAGE_LIMIT = 50
MAX_VOTER_PAGES_PER_OPTION = 40
MAX_VOTERS_RETURNED = 2000
MEMBER_PAGE_LIMIT = 200
MAX_MEMBER_PAGES = 10

Reason = Literal[
    "anonymous_poll", "voters_unavailable", "voter_read_failed",
    "voter_coverage_mismatch", "voter_page_limit", "poll_changed",
    "poll_recheck_failed", "chat_voter_identity_unavailable", "members_unavailable", "members_hidden",
    "member_read_failed", "member_coverage_mismatch", "member_page_limit",
    "profiles_unavailable", "voter_result_limit",
]
Sender = tuple[str, int]
PollView = Literal["summary", "voters", "nonvoters"]


class PollRequest(Request):
    chat_id: ChatId
    message_id: Id
    view: PollView = "summary"
    option_index: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def option_for_voters(self):
        if self.option_index is not None and self.view != "voters":
            raise ValueError("An option can only be selected in the voters view")
        return self


class ListChatMembersRequest(Request):
    chat_id: ChatId
    cursor: str | None = Field(default=None, max_length=512)
    limit: int = Field(default=200, ge=1, le=200)


class PollOption(OutputModel):
    option_index: int
    option_id: str
    text: UntrustedText
    voter_count: int | None
    voters_read: int | None = None


class PollDetails(OutputModel):
    question: UntrustedText
    type: Literal["pollTypeRegular", "pollTypeQuiz"]
    is_anonymous: bool
    can_get_voters: bool
    can_see_results: bool
    allows_multiple_answers: bool
    is_closed: bool
    total_voter_count: int | None
    options: list[PollOption]


class PollCandidate(OutputModel):
    user_id: int
    display_name: UntrustedText | None
    public_usernames: list[str] = Field(description="Active public @usernames from TDLib getUser.")
    profile_available: bool


class ListChatMembersResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: int
    members: list[PollCandidate] = Field(max_length=200)
    reported_member_count: int | None
    user_members_read: int
    members_complete: bool
    complete: bool
    incomplete_reasons: list[Reason]
    profiles_unavailable_count: int
    public_usernames_for_copy: str
    next_cursor: str | None


class PollVoter(OutputModel):
    sender_type: Literal["user", "chat"]
    sender_id: int
    option_indices: list[int] = Field(description="Indices join to poll.options[].option_index.")
    display_name: UntrustedText | None
    public_usernames: list[str]
    profile_available: bool | None = Field(description="Null when the vote was cast as a chat.")


class PollResult(OutputModel):
    trust_boundary: TrustBoundary = Field(default_factory=TrustBoundary)
    chat_id: int
    message_id: int
    view: PollView
    poll: PollDetails
    complete: bool
    voters_complete: bool | None = None
    members_complete: bool | None = None
    incomplete_reasons: list[Reason]
    unique_voters_read: int | None = None
    chat_voters_read: int | None = None
    reported_member_count: int | None = None
    user_members_read: int | None = None
    voters: list[PollVoter] | None = Field(default=None, description=(
        "One entry per native voter, with observed choices. Present only in the voters view."
    ))
    candidates: list[PollCandidate] | None = Field(default=None, description=(
        "Observed current user members absent from the complete voter list. Present only in nonvoters."
    ))
    with_public_username_count: int | None = None
    profiles_unavailable_count: int | None = None
    option_index: int | None = None
    public_usernames_for_copy: str | None = None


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
    return (poll["id"], poll["is_anonymous"], poll["can_get_voters"], poll["can_see_results"], poll["is_closed"],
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


def _copy_usernames(profiles: list[PollCandidate] | list[PollVoter]) -> str:
    handles: dict[str, str] = {}
    for row in profiles:
        if row.public_usernames:
            primary = row.public_usernames[0]
            handles.setdefault(primary.casefold(), primary)
    return " ".join(handles.values())


def _group_type(session, chat_id: int) -> dict:
    kind = cloud_chat(session, chat_id)["type"]
    if kind["@type"] not in {"chatTypeBasicGroup", "chatTypeSupergroup"} or kind.get("is_channel"):
        raise ValueError("Member lists are available only for accessible Telegram groups")
    return kind


def list_chat_members(session, request: ListChatMembersRequest) -> dict:
    kind = _group_type(session, request.chat_id)
    members, reported, reasons = _read_members(session, kind)
    user_ids = sorted(identity for sender_type, identity in members if sender_type == "messageSenderUser")
    # Bind pagination to the observed roster, so membership changes cannot silently
    # shift page boundaries and skip a member. Only materialize profiles on this page.
    digest = fingerprint({"operation": "list_chat_members", "chat_id": request.chat_id,
                          "members": sorted(members), "reported": reported, "reasons": reasons},
                         session.user_id)
    start = cursor_position(request.cursor, digest)
    if request.cursor is not None and start >= len(user_ids):
        from .tdlib_backend import CursorError
        raise CursorError("Member cursor is no longer valid; start a new listing")
    end = start + request.limit
    profiles = _profiles(session, user_ids[start:end])
    profiles_unavailable = sum(not profile.profile_available for profile in profiles)
    members_complete = not reasons
    if profiles_unavailable:
        reasons.append("profiles_unavailable")
    return ListChatMembersResult(
        chat_id=request.chat_id, members=profiles, reported_member_count=reported,
        user_members_read=len(user_ids), members_complete=members_complete, complete=not reasons,
        incomplete_reasons=reasons, profiles_unavailable_count=profiles_unavailable,
        public_usernames_for_copy=_copy_usernames(profiles),
        next_cursor=cursor_at(end, digest) if end < len(user_ids) else None,
    ).model_dump(mode="json")


def _read_votes(session, target: dict, poll: dict, options: list[PollOption]) -> tuple[dict[Sender, list[int]], Reason | None]:
    by_sender: dict[Sender, list[int]] = {}
    if poll["is_anonymous"]:
        return by_sender, "anonymous_poll"
    if not poll["can_get_voters"]:
        return by_sender, "voters_unavailable"

    for option in options:
        expected = poll["options"][option.option_index]["voter_count"]
        senders, reason = _read_option(session, target, option.option_index, expected)
        option.voters_read = len(senders)
        for sender in senders:
            by_sender.setdefault(sender, []).append(option.option_index)
        if reason:
            return by_sender, reason
    if len(by_sender) != poll["total_voter_count"]:
        return by_sender, "voter_coverage_mismatch"
    return by_sender, None


def _voter_profiles(session, by_sender: dict[Sender, list[int]]) -> list[PollVoter]:
    senders = sorted(by_sender)[:MAX_VOTERS_RETURNED]
    profiles = {profile.user_id: profile for profile in _profiles(
        session, [sender_id for kind, sender_id in senders if kind == "messageSenderUser"])}
    result = []
    for kind, sender_id in senders:
        profile = profiles.get(sender_id) if kind == "messageSenderUser" else None
        result.append(PollVoter(
            sender_type="user" if kind == "messageSenderUser" else "chat", sender_id=sender_id,
            option_indices=by_sender[kind, sender_id], display_name=profile.display_name if profile else None,
            public_usernames=profile.public_usernames if profile else [],
            profile_available=profile.profile_available if profile else None,
        ))
    return result


def get_poll(session, request: PollRequest) -> dict:
    target = {"chat_id": request.chat_id, "message_id": request.message_id}
    if request.view == "nonvoters":
        chat_type = _group_type(session, request.chat_id)
    else:
        cloud_chat(session, request.chat_id)

    poll = _read_poll(session, target)
    if request.option_index is not None and request.option_index >= len(poll["options"]):
        raise ValueError("The selected poll option does not exist")
    can_see_results = poll["can_see_results"]
    options = [
        PollOption(option_index=index, option_id=option["id"], text=text(option["text"]["text"]),
                   voter_count=option["voter_count"] if can_see_results else None)
        for index, option in enumerate(poll["options"])
    ]
    details = PollDetails(
        question=text(poll["question"]["text"]), type=poll["type"]["@type"],
        is_anonymous=poll["is_anonymous"], can_get_voters=poll["can_get_voters"],
        can_see_results=can_see_results, allows_multiple_answers=poll["allows_multiple_answers"],
        is_closed=poll["is_closed"], total_voter_count=poll["total_voter_count"] if can_see_results else None,
        options=options,
    )
    result = PollResult(**target, view=request.view, option_index=request.option_index,
                        poll=details, complete=True, incomplete_reasons=[])
    if request.view == "summary":
        return result.model_dump(mode="json")

    by_sender, vote_reason = _read_votes(session, target, poll, options)
    reasons = result.incomplete_reasons
    if vote_reason:
        reasons.append(vote_reason)
    result.unique_voters_read = len(by_sender)
    result.chat_voters_read = sum(kind == "messageSenderChat" for kind, _ in by_sender)
    result.voters_complete = vote_reason is None

    user_members: set[Sender] = set()
    if request.view == "nonvoters":
        if result.chat_voters_read:
            reasons.append("chat_voter_identity_unavailable")
        if result.voters_complete and not result.chat_voters_read:
            members, result.reported_member_count, member_reasons = _read_members(session, chat_type)
            user_members = {sender for sender in members if sender[0] == "messageSenderUser"}
            result.user_members_read = len(user_members)
            result.members_complete = not member_reasons
            reasons.extend(member_reasons)

    # Revalidate option identities even when a partial list would otherwise be returned.
    poll_stable = True
    if by_sender or result.voters_complete:
        try:
            if _poll_state(_read_poll(session, target)) != _poll_state(poll):
                reasons.append("poll_changed")
                poll_stable = False
        except (TdlibError, TimeoutError, ValueError):
            reasons.append("poll_recheck_failed")
            poll_stable = False
    result.voters_complete &= poll_stable

    if request.view == "voters":
        if request.option_index is not None:
            by_sender = {sender: indices for sender, indices in by_sender.items() if request.option_index in indices}
        if len(by_sender) > MAX_VOTERS_RETURNED:
            reasons.append("voter_result_limit")
        result.voters = _voter_profiles(session, by_sender) if poll_stable else []
        profiles = result.voters
    else:
        nonvoter_ids = sorted(user_id for _, user_id in user_members - by_sender.keys())
        result.candidates = _profiles(session, nonvoter_ids) if result.voters_complete else []
        profiles = result.candidates

    result.public_usernames_for_copy = _copy_usernames(profiles)
    result.with_public_username_count = sum(bool(row.public_usernames) for row in profiles)
    result.profiles_unavailable_count = sum(row.profile_available is False for row in profiles)
    if result.profiles_unavailable_count:
        reasons.append("profiles_unavailable")
    result.complete = not reasons
    return result.model_dump(mode="json")
