#!/usr/bin/env python3
"""Install and apply a background-style update in a disposable directory, without login.

Only explicit temporary client configuration files are touched. TDLib, Telegram
authorization, Keychain, user client settings and user services are not opened.
Dependencies come from the frozen lock using uv. Requires macOS and uv.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import tomllib
import zipfile


MCP_DISCOVERY_CHECK = """
import asyncio
import sys
from mcp import Client
from mcp.client.stdio import stdio_client, StdioServerParameters

async def main():
    parameters = StdioServerParameters(
        command='/bin/sh',
        args=[sys.argv[1]],
    )
    async with Client(stdio_client(parameters)) as client:
        result = await client.list_tools()
        expected = {
            'telegram_search_messages', 'telegram_get_message',
            'telegram_get_context', 'telegram_get_media',
            'telegram_list_voice_messages', 'telegram_transcribe_voice',
            'telegram_list_chats',
            'telegram_get_chat_history',
            'telegram_search_chat_messages',
            'telegram_download_file',
            'telegram_get_message_thread',
            'telegram_get_chat_draft',
            'telegram_get_scheduled_messages',
            'telegram_search_public_posts',
            'telegram_get_public_search_quota',
            'telegram_get_me', 'telegram_get_pin_info', 'telegram_get_pin_status',
            'telegram_get_group_upgrade_status',
            'telegram_react_to_message', 'telegram_get_reaction_status', 'telegram_get_poll',
            'telegram_resolve_message_link', 'telegram_get_message_link',
            'telegram_list_chat_folders', 'telegram_list_forum_topics',
            'telegram_list_chat_members', 'telegram_get_chat_changes',
            'telegram_get_scheduled_message_change_status',
            'telegram_get_message_engagement',
            'telegram_list_saved_topics',
            'telegram_get_saved_topic_history',
            'telegram_get_chat_event_log',
            'telegram_get_chat_message_counts',
            'telegram_get_newsfeed',
            'telegram_get_speech_recognition_languages',
            'telegram_transcribe_file',
            'telegram_get_checklist',
            'telegram_get_checklist_edit_status',
        }
        mode = sys.argv[2] if len(sys.argv) > 2 else 'default'
        sending = mode in {'sending', 'both', 'all'}
        pinning = mode in {'pinning', 'both', 'all', 'pinning-groups'}
        groups = mode in {'all', 'pinning-groups', 'groups'}
        if sending:
            expected.update({
                'telegram_prepare_message', 'telegram_send_message', 'telegram_get_send_status',
                'telegram_set_chat_draft', 'telegram_prepare_message_edit', 'telegram_edit_message',
                'telegram_get_edit_status', 'telegram_get_inline_bot_results', 'telegram_prepare_forward',
                'telegram_prepare_inline_message', 'telegram_prepare_scheduled_message_change',
                'telegram_apply_scheduled_message_change',
                'telegram_prepare_poll', 'telegram_prepare_poll_edit',
                'telegram_apply_poll_edit', 'telegram_get_poll_edit_status',
                'telegram_prepare_checklist', 'telegram_prepare_checklist_edit', 'telegram_apply_checklist_edit',
            })
        if pinning:
            expected.update({'telegram_pin_message', 'telegram_unpin_message'})
        if groups:
            expected.update({'telegram_prepare_group_upgrade', 'telegram_upgrade_group'})
        assert {tool.name for tool in result.tools} == expected
        assert len(result.tools) == 39 + (19 if sending else 0) + (2 if pinning else 0) + (2 if groups else 0)
        for tool in result.tools:
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is (tool.name not in {'telegram_transcribe_file', 'telegram_prepare_checklist', 'telegram_prepare_checklist_edit', 'telegram_apply_checklist_edit', 'telegram_prepare_poll', 'telegram_prepare_poll_edit', 'telegram_apply_poll_edit', 'telegram_react_to_message', 'telegram_prepare_message', 'telegram_send_message', 'telegram_transcribe_voice', 'telegram_download_file', 'telegram_get_chat_changes', 'telegram_prepare_scheduled_message_change', 'telegram_apply_scheduled_message_change', 'telegram_set_chat_draft', 'telegram_prepare_message_edit', 'telegram_edit_message', 'telegram_search_public_posts', 'telegram_pin_message', 'telegram_unpin_message', 'telegram_get_inline_bot_results', 'telegram_prepare_forward', 'telegram_prepare_inline_message', 'telegram_prepare_group_upgrade', 'telegram_upgrade_group'})
            assert tool.annotations.destructive_hint is (tool.name in {'telegram_apply_checklist_edit', 'telegram_apply_poll_edit', 'telegram_set_chat_draft', 'telegram_edit_message', 'telegram_unpin_message', 'telegram_upgrade_group', 'telegram_apply_scheduled_message_change', 'telegram_get_chat_changes'})
            if tool.name == 'telegram_search_public_posts':
                assert tool.annotations.idempotent_hint is False
                properties = tool.input_schema['properties']
                assert properties['user_confirmed']['type'] == 'boolean'
                assert properties['user_confirmed']['default'] is False
                assert 'confirmation_token' in properties
            if tool.name == 'telegram_get_public_search_quota':
                assert tool.annotations.idempotent_hint is True

# Initialize/list only: never invoke a tool or ask the service to connect.
asyncio.run(main())
print('PASS: installed MCP stdio handshake, tool set and annotations; mode=' + (sys.argv[2] if len(sys.argv) > 2 else 'default'))
"""

BACKGROUND_INSTALL_CHECK = """
import json
from pathlib import Path
import sys
from telegram_search_mcp.installation import RECEIPT, install

source, root, uv = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
receipt_source = (root / RECEIPT).read_bytes()
receipt = json.loads(receipt_source)
paths = {client: Path(path) for client, path in receipt['clients'].items()}
before = {client: path.read_bytes() for client, path in paths.items()}
install(source, root, uv=uv, python=sys.executable, clients=list(paths), paths=paths,
        registration_snapshot=before, expected_receipt=receipt_source)
assert all(path.read_bytes() == before[client] for client, path in paths.items())
assert json.loads((root / RECEIPT).read_bytes())['auto_update'] is False
print('PASS: background installation path preserves exact client settings and keeps scheduling off.')
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("The actual installer smoke test requires macOS")
    uv = shutil.which("uv")
    if uv is None:
        parser.error("uv must already be installed")
    spec = importlib.util.spec_from_file_location("release", Path(__file__).with_name("release.py"))
    assert spec is not None and spec.loader is not None
    release = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release)
    manifest = release.verify_archive(args.archive)
    with tempfile.TemporaryDirectory(prefix="telegram-search-install-check-") as temporary:
        root = Path(temporary).resolve()
        with zipfile.ZipFile(args.archive) as archive:
            archive.extractall(root / "unpacked")
        source = root / "unpacked" / release.PACKAGE_ROOT
        install = root / "application"
        codex = root / "codex" / "config.toml"
        gemini = root / "gemini" / "settings.json"
        codex.parent.mkdir()
        gemini.parent.mkdir()
        codex.write_text('model = "preserve-smoke-setting"\n')
        gemini.write_text(json.dumps({"ui": {"theme": "preserve-smoke-setting"}}))
        command = [
            "/bin/bash", str(source / "install-macos.command"), "--prepare-only",
            "--clients", "both", "--skip-system-deps", "--install-dir", str(install),
            "--codex-config", str(codex), "--gemini-config", str(gemini),
        ]
        # Do not override HOME: the installer receives exact disposable paths.
        subprocess.run(command, check=True, timeout=300)
        first = (install / "current").resolve(strict=True)
        subprocess.run([str(first / "tgsearch"), "--help"], check=True, timeout=30)
        first_python = first / ".venv" / "bin" / "python"
        subprocess.run([str(first_python), "-I", "-c", "import sys; from telegram_search_mcp import __version__; assert __version__ == sys.argv[1]", manifest["version"]], check=True, timeout=30)
        subprocess.run([str(first_python), "-I", "-c", BACKGROUND_INSTALL_CHECK, str(source), str(install), uv], check=True, timeout=300)
        second = (install / "current").resolve(strict=True)
        assert first != second, "Update must create a new immutable installation"
        assert first_python.is_file(), "Update must preserve the previous executable"
        codex_data = tomllib.loads(codex.read_text())
        gemini_data = json.loads(gemini.read_text())
        assert codex_data["model"] == "preserve-smoke-setting"
        assert gemini_data["ui"]["theme"] == "preserve-smoke-setting"
        assert "telegram_search" in codex_data["mcp_servers"]
        assert "telegram-search" in gemini_data["mcpServers"]
        for data in (codex_data["mcp_servers"]["telegram_search"], gemini_data["mcpServers"]["telegram-search"]):
            assert data["command"] == "/usr/bin/env"
            assert str(install / "launch-mcp.command") in data["args"]
        subprocess.run(
            [str(second / ".venv" / "bin" / "python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command")],
            check=True, timeout=30,
        )
        subprocess.run([str(second / "tgsearch"), "sending", "on"], check=True, timeout=30)
        subprocess.run([str(second / "client-config"), "verify", "--clients", "both", "--codex-config", str(codex), "--gemini-config", str(gemini)], check=True, timeout=30)
        subprocess.run([str(second / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "sending"], check=True, timeout=30)
        subprocess.run([str(second / "tgsearch"), "pinning", "on"], check=True, timeout=30)
        subprocess.run([str(second / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "both"], check=True, timeout=30)
        subprocess.run([str(second / "tgsearch"), "group-upgrades", "on"], check=True, timeout=30)
        subprocess.run([str(second / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "all"], check=True, timeout=30)
        subprocess.run([str(second / ".venv/bin/python"), "-I", "-c", BACKGROUND_INSTALL_CHECK, str(source), str(install), uv], check=True, timeout=300)
        third = (install / "current").resolve(strict=True)
        assert third != second
        subprocess.run([str(third / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "all"], check=True, timeout=30)
        subprocess.run([str(third / "tgsearch"), "sending", "off"], check=True, timeout=30)
        subprocess.run([str(third / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "pinning-groups"], check=True, timeout=30)
        subprocess.run([str(third / "tgsearch"), "group-upgrades", "off"], check=True, timeout=30)
        subprocess.run([str(third / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "pinning"], check=True, timeout=30)
        subprocess.run([str(third / "tgsearch"), "pinning", "off"], check=True, timeout=30)
        subprocess.run([str(third / ".venv/bin/python"), "-I", "-c", MCP_DISCOVERY_CHECK, str(install / "launch-mcp.command"), "default"], check=True, timeout=30)
        subprocess.run([str(third / "client-config"), "verify", "--clients", "both", "--codex-config", str(codex), "--gemini-config", str(gemini)], check=True, timeout=30)
        print("PASS: verified archive, real isolated installation, both client registrations, immutable background update, independent feature opt-ins, CLI import, and stable-launcher MCP discovery. No Telegram authorization or tool invocation performed.")


if __name__ == "__main__":
    main()
