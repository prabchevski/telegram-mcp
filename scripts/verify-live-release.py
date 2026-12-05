#!/usr/bin/env python3
"""Accept an installed release using an already authorized, owner-selected chat.

Run only after the owner explicitly approves live acceptance for this chat, using
the current installed Python with -I. No login, installation, registration,
sending, drafts, transcription, public search or read acknowledgements are run.
Normal Telegram reads may start the installed shared service and populate its
local cache. A mismatched running service is rejected, never restarted here.
Only counts and release/service checks are reported; chat content stays in memory.
By default, history acceptance requires more than twenty accessible messages.
The explicit group-upgrade mode instead checks one existing operation's status
for the selected old chat and expected new chat. It never prepares, applies or
retries an upgrade, and does not read messages, history, context or searches.
The poll mode checks the authorized identity and reads only one exact poll's
audience. It reports counts and omits the poll text, candidate names and IDs.
--output is the only explicit report-file write.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import sys


class AcceptanceError(RuntimeError):
    """A source-owned, content-free acceptance failure."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AcceptanceError(message)


def check_install(root: Path, version: str, revision: str) -> Path:
    import telegram_search_mcp
    from telegram_search_mcp.launchers import current_version, validate_launcher

    require(bool(sys.flags.isolated), "Run the current installed Python with -I")
    current = current_version(root)
    require(Path(sys.prefix).resolve() == current / ".venv", "Python is not from the current installation")
    receipt = json.loads((root / "installation.json").read_text())
    require(receipt.get("version") == version, "Installation receipt version mismatch")
    require(receipt.get("revision") == revision, "Installation receipt revision mismatch")
    require(telegram_search_mcp.__version__ == version, "Imported package version mismatch")
    source_revision = current / "SOURCE_REVISION"
    if source_revision.exists():
        require(source_revision.read_text().strip() == revision, "Installed source revision mismatch")
    # Also reject a source checkout or a stale wheel injected into this Python.
    for name in ("__init__", "server", "service", "service_client", "navigation", "tdlib_backend", "diagnostics"):
        module_name = "telegram_search_mcp" + ("." + name if name != "__init__" else "")
        spec = importlib.util.find_spec(module_name)
        require(spec is not None and spec.origin is not None, "Installed module is missing")
        origin = Path(spec.origin).resolve()
        require(origin.is_relative_to(current), "Imported module is outside the current installation")
        source = current / "src" / "telegram_search_mcp" / (name + ".py")
        require(hashlib.sha256(origin.read_bytes()).digest() == hashlib.sha256(source.read_bytes()).digest(),
                "Installed module differs from the current source")
    validate_launcher(root)
    return current


async def check_service(version: str, *, optional: bool = False) -> dict:
    from telegram_search_mcp.service_client import service_status

    status = await service_status(connect=False)
    if not status.get("running") and optional:
        require(not status.get("profile_busy"), "Telegram profile is busy without an available service")
        return {"running": False}
    require(status.get("running") is True and not status.get("stopping"), "Shared service is not available")
    require(status.get("version") == version, "Shared service version mismatch; activate the release first")
    return {"running": True, "version": status["version"], "protocol": status.get("protocol")}


async def call(client, tool: str, params: dict) -> dict:
    result = await client.call_tool(tool, params)
    require(not result.is_error, "MCP read returned an error")
    require(isinstance(result.structured_content, dict), "MCP read returned no structured result")
    return result.structured_content


def message_ids(rows: list, chat_id: int) -> list[int]:
    require(all(isinstance(row, dict) and row.get("chat_id") == chat_id
                and type(row.get("message_id")) is int and 0 < row["message_id"] < 2**53
                for row in rows), "Read returned invalid or unrelated messages")
    ids = [row["message_id"] for row in rows]
    require(len(ids) == len(set(ids)), "Read returned duplicate messages")
    return ids


async def pages(client, tool: str, params: dict, maximum: int) -> tuple[list, dict]:
    rows, cursors, counts = [], set(), []
    cursor = None
    for _ in range(maximum):
        page = await call(client, tool, {**params, "cursor": cursor})
        items = page.get("items")
        require(isinstance(items, list) and len(items) <= params["limit"], "Read exceeded its page limit")
        rows.extend(items)
        counts.append(len(items))
        ids = message_ids(rows, params["chat_id"])
        require(ids == sorted(ids, reverse=True), "Read order is not descending")
        cursor = page.get("next_cursor")
        if cursor is None:
            break
        require(isinstance(cursor, str) and cursor and cursor not in cursors, "Pagination cursor did not advance")
        cursors.add(cursor)
    return rows, {"page_counts": counts, "messages": len(rows), "has_more": cursor is not None,
                  "unique": True, "descending": True}


async def read_checks(client, chat_id: int, query: str | None, maximum: int) -> dict:
    # A fixed exclusive bound prevents newly arriving messages shifting page one.
    bound = datetime.now(timezone.utc).isoformat(timespec="seconds")
    params = {"chat_id": chat_id, "date_to": bound, "limit": 20}
    rows, history = await pages(client, "telegram_get_chat_history", params, maximum)
    require(len(rows) > 20, "Select a chat with more than twenty accessible messages to test the second page")
    single, _ = await pages(client, "telegram_get_chat_history", {**params, "limit": 1}, 20)
    require(message_ids(single, chat_id) == message_ids(rows[:20], chat_id),
            "Changing the history page size changed the first twenty messages")
    history["page_size_invariant"] = True
    anchor = next((row for row in rows if row.get("content_type") == "messageText"), None)
    require(anchor is not None, "Select a chat with an accessible text message to test context")
    context = await call(client, "telegram_get_context", {
        "chat_id": chat_id, "message_id": anchor["message_id"], "before": 2, "after": 2})
    context_rows = context.get("messages")
    require(isinstance(context_rows, list), "Context returned invalid messages")
    ids = message_ids(context_rows, chat_id)
    mid = anchor["message_id"]
    require(mid in ids and len(ids) <= 5 and ids == sorted(ids)
            and sum(value < mid for value in ids) <= 2 and sum(value > mid for value in ids) <= 2,
            "Context did not preserve its anchor, bounds or message order")
    report = {"history": history, "context": {"messages": len(ids), "anchor_present": True,
                                              "bounded": True, "ascending": True}}
    if query is not None:
        _, report["search"] = await pages(client, "telegram_search_chat_messages", {**params, "query": query}, maximum)
    return report


def native_chat_id(value) -> bool:
    return type(value) is int and -(2**53) < value < 2**53 and value != 0


def acceptance_scope(args) -> str:
    """Validate explicit scope before initialization or any installed/live check."""
    operation_id = getattr(args, "group_upgrade_operation_id", None)
    new_chat_id = getattr(args, "expected_new_chat_id", None)
    poll_message_id = getattr(args, "poll_message_id", None)
    expected_user_id = getattr(args, "expected_user_id", None)
    require((operation_id is None) == (new_chat_id is None),
            "Group-upgrade operation ID and expected new chat ID must be supplied together")
    if poll_message_id is not None or expected_user_id is not None:
        require(operation_id is None and getattr(args, "query", None) is None,
                "Poll acceptance cannot be combined with a query or upgrade status")
        require(native_chat_id(args.chat_id) and args.chat_id < 0
                and all(type(value) is int and 0 < value < 2**53
                        for value in (poll_message_id, expected_user_id)),
                "Poll acceptance requires native group, poll message and expected user IDs")
        return "poll_audience"
    if operation_id is None:
        return "history"
    require(isinstance(operation_id, str) and re.fullmatch(r"[0-9a-f]{32}", operation_id) is not None,
            "Group-upgrade operation ID must be 32 lowercase hexadecimal characters")
    require(native_chat_id(args.chat_id) and native_chat_id(new_chat_id)
            and args.chat_id != new_chat_id, "Group-upgrade acceptance requires distinct native old and new chat IDs")
    require(getattr(args, "query", None) is None,
            "A query cannot be combined with group-upgrade status acceptance")
    return "existing_group_upgrade_status"


async def group_upgrade_checks(client, chat_id: int, operation_id: str, new_chat_id: int) -> dict:
    # Validate even direct callers before making the sole allowed read.
    require(acceptance_scope(argparse.Namespace(chat_id=chat_id, group_upgrade_operation_id=operation_id,
        expected_new_chat_id=new_chat_id, query=None)) == "existing_group_upgrade_status",
        "Group-upgrade acceptance requires an operation ID and expected new chat ID")
    result = await call(client, "telegram_get_group_upgrade_status", {"operation_id": operation_id})
    require(result.get("operation_id") == operation_id, "Group-upgrade read returned another operation")
    require(native_chat_id(result.get("chat_id")) and result["chat_id"] == chat_id,
            "Group-upgrade read returned another original chat")
    require(native_chat_id(result.get("new_chat_id")) and result["new_chat_id"] == new_chat_id
            and result["new_chat_id"] != result["chat_id"], "Group-upgrade read returned another new chat")
    require(all(type(result.get(key)) is int and 0 < result[key] < 2**53
                for key in ("basic_group_id", "new_supergroup_id")),
            "Group-upgrade read returned invalid native group identities")
    require(result.get("status") == "upgraded" and result.get("dispatched") is True
            and result.get("error") is None, "Existing group upgrade is not confirmed as completed")
    return {"acceptance_scope": "existing_group_upgrade_status", "migration_status": "passed"}


async def poll_checks(client, chat_id: int, message_id: int, user_id: int) -> dict:
    from telegram_search_mcp.poll_audience import PollResult

    identity = await call(client, "telegram_get_me", {})
    require(type(identity.get("user_id")) is int and identity["user_id"] == user_id,
            "The linked Telegram account does not match the requested user")
    views = {}
    for view in ("summary", "voters", "nonvoters"):
        raw = await call(client, "telegram_get_poll", {"chat_id": chat_id, "message_id": message_id, "view": view})
        result = PollResult.model_validate(raw)
        require((result.chat_id, result.message_id, result.view) == (chat_id, message_id, view),
                "Poll read returned another target or view")
        require(result.complete and not result.incomplete_reasons, "The selected poll did not yield complete results")
        views[view] = result

    summary, votes, audience = (views[view] for view in ("summary", "voters", "nonvoters"))
    require(summary.voters is None and summary.candidates is None and votes.voters is not None
            and votes.candidates is None and audience.voters is None and audience.candidates is not None,
            "Poll view returned identities outside its scope")
    require(votes.voters_complete is True and audience.voters_complete is True and audience.members_complete is True
            and audience.profiles_unavailable_count == votes.profiles_unavailable_count == 0,
            "The selected poll did not yield complete voters and audience")
    total = summary.poll.total_voter_count
    require(total == votes.poll.total_voter_count == audience.poll.total_voter_count
            == votes.unique_voters_read == audience.unique_voters_read == len(votes.voters),
            "Unique voter counts did not reconcile")

    def options(result):
        return [(option.option_index, option.option_id, option.voter_count) for option in result.poll.options]

    require(options(summary) == options(votes) == options(audience), "Poll options changed between views")
    known_indices = {index for index, _, _ in options(votes)}
    observed = Counter(index for row in votes.voters for index in row.option_indices)
    require(set(observed) <= known_indices and all(
        0 < len(set(row.option_indices)) == len(row.option_indices) for row in votes.voters
    ) and all(observed[option.option_index] == option.voter_count == option.voters_read for option in votes.poll.options),
        "The voter choices did not match the option counts")

    voters = {(row.sender_type, row.sender_id) for row in votes.voters}
    candidates = {("user", row.user_id) for row in audience.candidates}
    require(len(voters) == len(votes.voters) and len(candidates) == len(audience.candidates)
            and voters.isdisjoint(candidates) and audience.reported_member_count is not None
            and audience.user_members_read is not None
            and len(candidates) <= audience.user_members_read <= audience.reported_member_count,
            "Poll candidate identities or counts did not reconcile")
    handles = {handle.casefold() for row in audience.candidates for handle in row.public_usernames}
    require(sum(bool(row.public_usernames) for row in audience.candidates) == audience.with_public_username_count
            and all(re.fullmatch(r"@[A-Za-z0-9_]{1,32}", handle) for handle in handles),
            "Poll candidate usernames did not reconcile")
    return {"acceptance_scope": "poll_audience", "members": audience.user_members_read,
            "voters": total, "choices": sum(observed.values()), "nonvoters": len(candidates),
            "with_public_username": audience.with_public_username_count,
            "distinct_public_usernames": len(handles), "coverage": "complete"}


async def verify(args) -> dict:
    scope = acceptance_scope(args)
    from mcp import Client
    from mcp.client.stdio import stdio_client, StdioServerParameters
    from telegram_search_mcp.launchers import LAUNCHER_NAME

    current = check_install(args.install_root, args.version, args.revision)
    await check_service(args.version, optional=True)
    launcher = args.install_root / LAUNCHER_NAME
    if os.name == "nt":
        command, arguments = "powershell.exe", ["-NoProfile", "-NonInteractive", "-File", str(launcher)]
    else:
        command, arguments = "/bin/sh", [str(launcher)]
    parameters = StdioServerParameters(command=command, args=arguments)
    with open(os.devnull, "w") as errors:
        async with Client(stdio_client(parameters, errlog=errors)) as client:
            require(client.server_info is not None and client.server_info.version == args.version,
                    "MCP proxy version mismatch")
            # Discovery does not connect TDLib; the first authorized read does.
            await client.list_tools()
            if scope == "existing_group_upgrade_status":
                checks = await group_upgrade_checks(client, args.chat_id,
                    args.group_upgrade_operation_id, args.expected_new_chat_id)
            elif scope == "poll_audience":
                checks = await poll_checks(client, args.chat_id, args.poll_message_id, args.expected_user_id)
            else:
                checks = await read_checks(client, args.chat_id, args.query, args.pages)
            service = await check_service(args.version)
    # Catch an update racing the bounded acceptance run.
    require(check_install(args.install_root, args.version, args.revision) == current,
            "Current installation changed during acceptance")
    return {"status": "passed", "version": args.version, "revision": args.revision,
            "installed_source_matches": True, "stdio_proxy_matches": True, "service": service, **checks}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--chat-id", required=True, type=int)
    parser.add_argument("--group-upgrade-operation-id",
        help="Read only this existing upgrade operation instead of running history acceptance")
    parser.add_argument("--expected-new-chat-id", type=int,
        help="Expected migrated chat ID; required together with --group-upgrade-operation-id")
    parser.add_argument("--poll-message-id", type=int,
        help="Native message ID of the exact poll to read instead of running history acceptance")
    parser.add_argument("--expected-user-id", type=int,
        help="Expected linked Telegram user ID; required together with --poll-message-id")
    parser.add_argument("--query")
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if (not args.install_root.is_absolute() or not re.fullmatch(r"\d+\.\d+\.\d+", args.version)
            or not re.fullmatch(r"[0-9a-f]{40}", args.revision) or not args.chat_id
            or not 2 <= args.pages <= 20 or (args.query is not None and not 2 <= len(args.query.strip()) <= 200)):
        parser.error("Use an absolute install root, semantic version, full lowercase revision, nonzero chat ID, 2..20 pages and an optional 2..200 character query")
    try:
        acceptance_scope(args)
    except AcceptanceError as exc:
        parser.error(str(exc))
    logging.disable(logging.CRITICAL)
    try:
        report = asyncio.run(verify(args))
    except Exception as exc:
        report = {"status": "failed", "error_type": type(exc).__name__}
        if isinstance(exc, AcceptanceError):
            report["check"] = str(exc)
    rendered = json.dumps(report, indent=2) + "\n"
    if args.output is not None:
        args.output.write_text(rendered)
    print(rendered, end="")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
