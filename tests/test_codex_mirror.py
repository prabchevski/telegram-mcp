"""Secondary Codex configuration tests with disposable files and no Telegram login."""
import json
from pathlib import Path
import stat

import pytest

from telegram_search_mcp import activation, codex_mirror, installation, registration, updater
from telegram_search_mcp.group_upgrade_settings import set_group_upgrades
from telegram_search_mcp.pinning_settings import set_pinning
from telegram_search_mcp.sending_settings import set_sending
from test_managed_updates import REVISION, downloaded_update, make_version, managed, write_entry

pytestmark = pytest.mark.usefixtures("trusted_macos_env_launcher")

PREFIX = b'# keep leading bytes\r\nmodel = "test"\r\n\r\n'
SUFFIX = b'\r\n# keep this comment\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
POLICY = b'default_tools_approval_mode = "never"\r\n'


def config_data(main, tools=None, *, include_allowlist=True):
    primary = codex_mirror.entry(main.read_bytes())
    command, args = (json.dumps(primary[field]).encode() for field in ("command", "args"))
    before = PREFIX + b'[mcp_servers.telegram_search]\r\ncommand = ' + command + b'\r\nargs = ' + args + b'\r\n'
    values = primary["enabled_tools"] if tools is None else tools
    block = [b'enabled_tools = [\r\n', *(f'  "{name}",\r\n'.encode() for name in values), b']\r\n']
    return before + (b"".join(block) if include_allowlist else b"") + POLICY + SUFFIX


@pytest.fixture
def mirror(managed):
    root, version, primary = managed
    secondary = root / "bb" / "config.toml"
    secondary.parent.mkdir()
    secondary.write_bytes(config_data(primary))
    secondary.chmod(0o600)
    codex_mirror.configure(root, secondary)
    return root, version, primary, secondary


def assert_parity(root, main, secondary):
    assert codex_mirror.entry(main.read_bytes())["enabled_tools"] == codex_mirror.entry(secondary.read_bytes())["enabled_tools"]
    assert codex_mirror.status(root) == {"status": "in_sync", "enabled_tools_match": True, "private_mode": True}
    assert stat.S_IMODE(secondary.stat().st_mode) == 0o600


@pytest.mark.parametrize("setter,example", [
    (set_sending, "telegram_send_message"), (set_pinning, "telegram_pin_message"),
    (set_group_upgrades, "telegram_upgrade_group"),
])
def test_policy_adds_and_removes_tools_in_both_configs(mirror, setter, example):
    root, _, main, secondary = mirror
    before = secondary.read_bytes()
    receipt = (root / installation.RECEIPT).read_bytes()
    for enabled in (True, False):
        setter(root, enabled)
        assert_parity(root, main, secondary)
        tools = codex_mirror.entry(secondary.read_bytes())["enabled_tools"]
        assert (example in tools) is enabled
        source = secondary.read_bytes()
        assert source.startswith(before.split(b"enabled_tools", 1)[0])
        assert source.endswith(POLICY + SUFFIX)
    assert (root / installation.RECEIPT).read_bytes() == receipt


@pytest.mark.parametrize("mode", ["file_missing", "section_missing"])
def test_missing_secondary_file_or_section_is_only_reported(managed, monkeypatch, mode):
    root, version, main = managed
    secondary = root / "bb" / "config.toml"
    if mode == "section_missing":
        secondary.parent.mkdir()
        secondary.write_bytes(PREFIX + SUFFIX)
    codex_mirror.configure(root, secondary)
    set_sending(root, True)
    monkeypatch.setattr(activation, "running_version", lambda: version)
    monkeypatch.setattr(updater, "checked_revision", lambda: None)
    result = updater.update(root)
    assert result["codex_mirror"] == {"status": mode}
    if mode == "file_missing":
        assert not secondary.parent.exists()
    else:
        assert list(secondary.parent.iterdir()) == [secondary]
        assert secondary.read_bytes() == PREFIX + SUFFIX


def test_add_missing_allowlist_to_matching_block(managed):
    root, _, main = managed
    secondary = root / "other.toml"
    secondary.write_bytes(config_data(main, include_allowlist=False))
    secondary.chmod(0o600)
    codex_mirror.configure(root, secondary)
    assert_parity(root, main, secondary)
    assert b'[mcp_servers.telegram_search]\r\nenabled_tools = [' in secondary.read_bytes()
    assert secondary.read_bytes().endswith(POLICY + SUFFIX)


def test_managed_update_mirrors_rename_addition_and_removal(mirror, monkeypatch):
    root, old, main, secondary = mirror
    downloaded_update(monkeypatch)
    new = make_version(root, "new-catalog")
    monkeypatch.setattr(installation, "_stage_version", lambda *args: new)
    monkeypatch.setattr(updater, "configure_schedule", lambda *args: pytest.fail("must not reload schedule"))
    monkeypatch.setattr(activation, "running_version", lambda: old)
    expected_entry = registration.expected_entry
    primary_before = codex_mirror.entry(main.read_bytes())
    tools = primary_before["enabled_tools"][2:] + ["telegram_renamed_tool", "telegram_new_tool"]
    real_write = registration.atomic_write
    snapshots = []

    def observe_write(path, contents, *, expected):
        backup = real_write(path, contents, expected=expected)
        assert set(codex_mirror.entry(secondary.read_bytes())["enabled_tools"]) <= set(
            codex_mirror.entry(main.read_bytes())["enabled_tools"])
        snapshots.append(path)
        return backup

    monkeypatch.setattr(registration, "atomic_write", observe_write)

    def new_schema(*args, **kwargs):
        return {**expected_entry(*args, **kwargs), "enabled_tools": tools}

    def activate(*args, **kwargs):
        monkeypatch.setattr(activation, "running_version", lambda: new)
        monkeypatch.setattr(activation, "expected_entry", new_schema)
        monkeypatch.setattr(registration, "expected_entry", new_schema)
        # Model a previous complete catalog recognized by the normal migration.
        monkeypatch.setattr(activation, "managed_refresh_entry", lambda client, existing, wanted:
            registration.policy_preserving_entry(client, existing, wanted, compatible_entries=(primary_before,)))
        activation.migrate(root)

    monkeypatch.setattr(updater.subprocess, "run", activate)
    result = updater.update(root, scheduled=True)
    assert result["status"] == "updated"
    assert result["codex_mirror"]["enabled_tools_match"] is True
    assert installation.read_receipt(root)["revision"] == REVISION
    assert codex_mirror.entry(secondary.read_bytes())["enabled_tools"] == tools
    assert snapshots == [secondary, main, secondary]
    assert_parity(root, main, secondary)


def test_failed_expansion_rolls_back_policy_and_both_configs(mirror, monkeypatch):
    root, _, main, secondary = mirror
    main_before, secondary_before = main.read_bytes(), secondary.read_bytes()
    write = registration.atomic_write

    def fail_secondary(path, contents, *, expected):
        if path == secondary:
            raise OSError("secondary write failed")
        return write(path, contents, expected=expected)

    monkeypatch.setattr(registration, "atomic_write", fail_secondary)
    with pytest.raises(OSError, match="secondary write failed"):
        set_sending(root, True)
    assert (main.read_bytes(), secondary.read_bytes()) == (main_before, secondary_before)
    assert not (root / "sending.json").exists()


def test_primary_owner_filter_is_copied_without_restoring_primary(mirror, monkeypatch):
    root, version, main, secondary = mirror
    primary = codex_mirror.entry(main.read_bytes())
    primary["enabled_tools"] = primary["enabled_tools"][:2]
    write_entry("codex", main, primary)
    before = main.read_bytes()
    monkeypatch.setattr(activation, "running_version", lambda: version)
    assert activation.migrate(root)["skipped"] == ["codex"]
    assert main.read_bytes() == before
    assert_parity(root, main, secondary)


def test_unregister_revokes_secondary_allowlist_without_restoring_registration(mirror):
    root, version, main, secondary = mirror
    registration.configure("unregister", clients=["codex"], python=str(version / ".venv/bin/python"),
                           paths={"codex": main}, install_root=root)
    assert codex_mirror.entry(main.read_bytes()) is None
    assert codex_mirror.entry(secondary.read_bytes())["enabled_tools"] == []
    assert secondary.read_bytes().endswith(POLICY + SUFFIX)


def test_update_check_reports_drift_without_writing(mirror, monkeypatch):
    root, _, main, secondary = mirror
    changed = config_data(main, ["old_tool"])
    secondary.write_bytes(changed)
    monkeypatch.setattr(updater, "checked_revision", lambda: None)
    assert updater.update(root, check_only=True)["codex_mirror"] == {
        "status": "out_of_sync", "enabled_tools_match": False, "private_mode": True}
    assert secondary.read_bytes() == changed
    assert not (root / updater.STATUS_FILE).exists()
