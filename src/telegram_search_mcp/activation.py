"""Complete an old updater's activation without restoring user-edited settings.

0.6 installs new code but deliberately leaves registrations untouched. This code
runs from the activated version on the next scheduled update or MCP start; it
never runs during imports/staging and never opens a Telegram profile.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from .config_io import atomic_write, read_source
from .installation import installation_lock, read_receipt
from .launchers import current_version, installed_root
from .registration import ALIASES, NAMES, _load, configure, expected_entry, policy_preserving_entry
from .tool_catalog import INSIGHT_TOOLS, CHECKLIST_WRITE_TOOLS
from .tool_catalog import EDIT_TOOLS as CURRENT_EDIT_TOOLS
from .tool_catalog import NAVIGATION_AND_CHANGE_TOOLS, POLL_WRITE_TOOLS, REACTION_TOOLS, SCHEDULE_CHANGE_TOOLS
from .tool_catalog import RELAY_TOOLS as CURRENT_RELAY_TOOLS

NOTICE = "update-notice.json"
VOICE_TOOLS = {"telegram_list_voice_messages", "telegram_transcribe_voice"}
BASE_TOOLS = {"telegram_search_messages", "telegram_get_message", "telegram_get_context", "telegram_get_media"}
OLD_SEND_TOOLS = {"telegram_prepare_message", "telegram_send_message", "telegram_get_send_status"}
EDIT_TOOLS = set(CURRENT_EDIT_TOOLS)
RELAY_TOOLS = set(CURRENT_RELAY_TOOLS)
POLL_TOOL = "telegram_get_poll"
LEGACY_POLL_TOOL = "telegram_get_poll_nonvoters"
NEW_TOOLS = {*INSIGHT_TOOLS, *CHECKLIST_WRITE_TOOLS}
NAVIGATION_AND_LATER_TOOLS = {*NEW_TOOLS, *NAVIGATION_AND_CHANGE_TOOLS, *SCHEDULE_CHANGE_TOOLS, *POLL_WRITE_TOOLS}
REACTION_AND_LATER_TOOLS = {*REACTION_TOOLS, POLL_TOOL, *NAVIGATION_AND_LATER_TOOLS}
GROUP_UPGRADE_RELEASE_TOOLS = {"telegram_prepare_group_upgrade", "telegram_upgrade_group",
                               "telegram_get_group_upgrade_status"}
PINNING_RELEASE_TOOLS = {"telegram_get_me", "telegram_get_pin_info", "telegram_get_pin_status",
                         "telegram_pin_message", "telegram_unpin_message"}
RESTART_MESSAGE = "Telegram MCP updated. Restart Codex / Gemini CLI to enable the new Telegram tools. Your Telegram login is preserved."


def running_version() -> Path:
    return Path(__file__).resolve().parents[2]


def legacy_entry(client: str, wanted: dict) -> dict:
    """Exact 0.6 generated entry, including the original sending preference."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool in BASE_TOOLS | OLD_SEND_TOOLS]
    if client == "gemini":
        result["description"] = (
            "Local Telegram search and optional text/document sending (unofficial)"
            if "telegram_send_message" in result[key]
            else "Local bounded read-only Telegram search (unofficial)"
        )
    return result


def previous_entry(client: str, wanted: dict) -> dict:
    """Exact 0.7 generated entry; preserve the owner's sending preference."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool in BASE_TOOLS | VOICE_TOOLS | OLD_SEND_TOOLS]
    if client == "gemini":
        result["description"] = (
            "Local Telegram search, native voice transcription and optional text/document sending (unofficial)"
            if "telegram_send_message" in result[key]
            else "Local bounded Telegram search and native voice transcription (unofficial)"
        )
    return result


def navigation_entry(client: str, wanted: dict) -> dict:
    """Exact 0.8 registration before public posts, including sending preference."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in {
        "telegram_search_public_posts", "telegram_get_public_search_quota",
    } | EDIT_TOOLS | PINNING_RELEASE_TOOLS | RELAY_TOOLS | GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    if client == "gemini":
        result["description"] = (
            "Local Telegram history, files, voice, drafts and optional scheduled sending (unofficial)"
            if "telegram_send_message" in result[key]
            else "Local Telegram chat history, files and voice transcription (unofficial)"
        )
    return result


def initial_public_entry(client: str, wanted: dict) -> dict:
    """Exact 0.9.0 registration, before the quota/consent tool."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in {"telegram_get_public_search_quota"} | EDIT_TOOLS | PINNING_RELEASE_TOOLS | RELAY_TOOLS | GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    return result


def before_editing_entry(client: str, wanted: dict) -> dict:
    """Exact 0.9.1–0.9.3 registration before own-message editing tools."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in EDIT_TOOLS | PINNING_RELEASE_TOOLS | RELAY_TOOLS | GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    return result


def before_pinning_entry(client: str, wanted: dict) -> dict:
    """Exact 0.10–0.11.2 registration; pinning was not an available capability."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in PINNING_RELEASE_TOOLS | RELAY_TOOLS | GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    return result


def before_relaying_entry(client: str, wanted: dict) -> dict:
    """Exact 0.12 registration before forwards and inline bot queries."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in RELAY_TOOLS | GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    return result


def before_group_upgrades_entry(client: str, wanted: dict) -> dict:
    """Exact 0.13 registration before optional basic-group migration."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in GROUP_UPGRADE_RELEASE_TOOLS | REACTION_AND_LATER_TOOLS]
    return result


def before_reactions_entry(client: str, wanted: dict) -> dict:
    """Exact 0.14 registration before checkmark reactions."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in REACTION_AND_LATER_TOOLS]
    return result


def before_poll_audience_entry(client: str, wanted: dict) -> dict:
    """Exact 0.15 registration before poll audience reads."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in {POLL_TOOL} | NAVIGATION_AND_LATER_TOOLS]
    return result


def before_poll_views_entry(client: str, wanted: dict) -> dict:
    """Exact 0.16 registration before the poll tool was renamed."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [LEGACY_POLL_TOOL if tool == POLL_TOOL else tool for tool in wanted[key]
                   if tool not in NAVIGATION_AND_LATER_TOOLS]
    return result


def before_navigation_and_changes_entry(client: str, wanted: dict) -> dict:
    """Exact 0.17 registration before expanded navigation and queue tools."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in NAVIGATION_AND_LATER_TOOLS]
    return result


def before_poll_writes_entry(client: str, wanted: dict) -> dict:
    """Exact 0.18 registration before native poll writes."""
    result = dict(wanted)
    key = "enabled_tools" if client == "codex" else "includeTools"
    result[key] = [tool for tool in wanted[key] if tool not in {*POLL_WRITE_TOOLS, *NEW_TOOLS}]
    return result


def before_insights_entry(client: str, wanted: dict) -> dict:
    """Exact 0.19 through 0.21 registrations, including optional local features."""
    key = "enabled_tools" if client == "codex" else "includeTools"
    return {**wanted, key: [tool for tool in wanted[key] if tool not in NEW_TOOLS]}


def managed_refresh_entry(client: str, existing: object, wanted: dict) -> dict | None:
    """Recognize complete historical tool lists without resetting owner policy."""
    return policy_preserving_entry(client, existing, wanted, compatible_entries=(
        legacy_entry(client, wanted), previous_entry(client, wanted),
        navigation_entry(client, wanted), initial_public_entry(client, wanted),
        before_editing_entry(client, wanted), before_pinning_entry(client, wanted),
        before_relaying_entry(client, wanted), before_group_upgrades_entry(client, wanted),
        before_reactions_entry(client, wanted), before_poll_audience_entry(client, wanted),
        before_poll_views_entry(client, wanted), before_navigation_and_changes_entry(client, wanted),
        before_poll_writes_entry(client, wanted), before_insights_entry(client, wanted),
    ))


def read_notice(root: Path) -> dict | None:
    source = read_source(root / NOTICE)
    return json.loads(source) if source is not None else None


def notify_restart() -> bool:
    if sys.platform != "darwin":
        return False
    # Fixed strings only; no retrieved content, user input or config paths.
    try:
        result = subprocess.run([
            "/usr/bin/osascript", "-e",
            'display notification "Restart Codex / Gemini CLI to enable the new Telegram tools. Telegram login is preserved." with title "Telegram MCP updated"',
        ], capture_output=True, timeout=5, check=False)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def migrate(root: Path, *, notify: bool = False) -> dict:
    with installation_lock(root):
        version = current_version(root)
        if version != running_version():
            return {"status": "inactive_version"}
        receipt = read_receipt(root)
        targets, snapshots, skipped = {}, {}, []
        for client, value in receipt.get("clients", {}).items():
            path = Path(value)
            source = read_source(path)
            entry = _load(client, path, source).get(NAMES[client], {}).get(ALIASES[client])
            wanted = expected_entry(client, str(version / ".venv/bin/python"), root)
            refreshed = managed_refresh_entry(client, entry, wanted)
            if refreshed is None:
                skipped.append(client)
                continue
            if entry == refreshed:
                continue
            targets[client], snapshots[client] = path, source
        if targets:
            # Re-check snapshots INSIDE the client configuration locks as well.
            configure("register", clients=list(targets), python=str(version / ".venv/bin/python"),
                      paths=targets, install_root=root, expected_sources=snapshots, preserve_policy=True)
            before = read_source(root / NOTICE)
            notice = {"version": receipt["version"], "clients": list(targets),
                      "message": RESTART_MESSAGE, "notification_requested": False}
            atomic_write(root / NOTICE, (json.dumps(notice, indent=2) + "\n").encode(), expected=before)
        if "codex" not in targets:
            from .codex_mirror import synchronize
            synchronize(root)
        notice = read_notice(root)
        if notify and notice and not notice.get("notification_requested") and notify_restart():
            before = read_source(root / NOTICE)
            notice["notification_requested"] = True
            atomic_write(root / NOTICE, (json.dumps(notice, indent=2) + "\n").encode(), expected=before)
        return {"status": "migrated" if targets else "unchanged", "clients": list(targets), "skipped": skipped}


def on_mcp_start() -> None:
    root = installed_root()
    if root is None:
        return
    try:
        result = migrate(root, notify=True)
        if result["status"] == "migrated":
            print(RESTART_MESSAGE, file=sys.stderr)
    except (OSError, RuntimeError, ValueError):
        # An active installation or edited config must not break existing reads.
        print("Telegram MCP: client settings could not be refreshed; see tgsearch updates status or rerun the installer.", file=sys.stderr)


if __name__ == "__main__":
    root = installed_root()
    if root is None:
        raise SystemExit("Run activation from an installed copy")
    print(json.dumps(migrate(root, notify=True)))
