"""Mirror the managed Codex allowlist into one explicitly selected existing config."""
from __future__ import annotations

import json
import re
import stat
from pathlib import Path
import tomllib

from .config_io import atomic_write, read_source, validate_path

SETTING = "codex-mirror.json"
HEADER = re.compile(r"[ \t]*\[mcp_servers\.telegram_search\][ \t]*(?:#.*)?")
ASSIGNMENT = re.compile(r"""([ \t]*(?:enabled_tools|"enabled_tools"|'enabled_tools')[ \t]*=[ \t]*)""")


def destination(root: Path) -> Path | None:
    data = read_source(root / SETTING)
    if data is None:
        return None
    try:
        path = Path(json.loads(data)["path"])
        if not path.is_absolute():
            raise ValueError
        return path
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Invalid secondary Codex configuration setting") from None


def entry(data: bytes | None) -> dict | None:
    try:
        value = tomllib.loads((data or b"").decode()).get("mcp_servers", {}).get("telegram_search")
    except (ValueError, AttributeError):
        raise RuntimeError("Invalid Codex configuration; secondary synchronization stopped") from None
    if value is not None and not isinstance(value, dict):
        raise RuntimeError("Invalid Telegram MCP registration in Codex configuration")
    return value


def allowlist(value: dict | None) -> list[str]:
    tools = None if value is None else value.get("enabled_tools")
    if tools is None:
        return []
    if not isinstance(tools, list) or not all(isinstance(tool, str) for tool in tools):
        raise RuntimeError("Invalid Telegram MCP tool allowlist")
    return tools


def permitted(value: dict | None) -> list[str]:
    if value is None or value.get("enabled") is False:
        return []
    blocked = value.get("disabled_tools", [])
    if not isinstance(blocked, list) or not all(isinstance(tool, str) for tool in blocked):
        raise RuntimeError("Invalid disabled Telegram MCP tool list")
    return [tool for tool in allowlist(value) if tool not in blocked]


def replace_allowlist(data: bytes, tools: list[str]) -> bytes:
    """Replace one TOML assignment, keeping all bytes before and after it."""
    source = data.decode()
    lines = source.splitlines(keepends=True)
    headers = [i for i, line in enumerate(lines) if HEADER.fullmatch(line.rstrip("\r\n"))]
    if len(headers) != 1:
        raise RuntimeError("Cannot safely locate the secondary Codex Telegram section")
    start = headers[0]
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"[ \t]*\[", lines[i])), len(lines))
    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    rendered = json.dumps(tools, ensure_ascii=False)
    parsed = tomllib.loads(source)
    telegram = parsed["mcp_servers"]["telegram_search"]
    if "enabled_tools" not in telegram:
        if not lines[start].endswith("\n"):
            lines[start] += newline
        lines.insert(start + 1, "enabled_tools = " + rendered + newline)
    else:
        matches = [(i, match) for i in range(start + 1, end) if (match := ASSIGNMENT.match(lines[i]))]
        if len(matches) != 1:
            raise RuntimeError("Cannot safely locate the secondary Codex tool allowlist")
        first, match = matches[0]
        for last in range(first, end):
            try:
                assignment = tomllib.loads("".join(lines[first:last + 1]))
            except tomllib.TOMLDecodeError:
                continue
            if assignment == {"enabled_tools": telegram["enabled_tools"]}:
                ending = "\r\n" if lines[last].endswith("\r\n") else "\n" if lines[last].endswith("\n") else ""
                lines[first:last + 1] = [match[1] + rendered + ending]
                break
        else:
            raise RuntimeError("Cannot safely isolate the secondary Codex tool allowlist")
    result = "".join(lines)
    telegram["enabled_tools"] = tools
    try:
        if tomllib.loads(result) == parsed:
            return result.encode()
    except tomllib.TOMLDecodeError:
        pass
    raise RuntimeError("Secondary Codex edit would affect other settings")


def existing_destination(root: Path, primary: Path) -> Path | None:
    from .installation import read_receipt

    path = destination(root)
    if path is not None and read_receipt(root).get("clients", {}).get("codex") == str(primary):
        if path.resolve() == primary.resolve():
            raise RuntimeError("The secondary Codex config must be a distinct file")
        if entry(read_source(path)) is not None:
            return path
    return None


def matches_launcher(value: dict, expected: dict) -> bool:
    return all(value.get(key) == expected[key] for key in ("command", "args"))


def planned_writes(path: Path, data: bytes | None, old_primary: bytes | None, new_primary: bytes | None,
                   expected: dict) -> tuple[tuple | None, tuple | None]:
    target = entry(data)
    if target is None:
        return None, None
    if not matches_launcher(target, expected):
        return None, None
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise RuntimeError("Secondary Codex configuration must have mode 0600")
    before, after = entry(old_primary), entry(new_primary)
    old_tools = permitted(before) if before is not None and matches_launcher(before, expected) else []
    new_tools = permitted(after) if after is not None and matches_launcher(after, expected) else []
    existing = allowlist(target)
    current = data
    shrink = None
    if "enabled_tools" not in target or not set(existing) <= set(old_tools) & set(new_tools):
        safe = [tool for tool in existing if tool in old_tools and tool in new_tools]
        current = replace_allowlist(data, safe)
        shrink = (path, data, current)
        existing = safe
    grow = None
    if existing != new_tools:
        grow = (path, current, replace_allowlist(current, new_tools))
    return shrink, grow


def synchronize(root: Path) -> None:
    """Reconcile an existing mirror when activation has no primary edits."""
    from .installation import read_receipt
    from .launchers import current_version
    from .registration import config_locks, expected_entry, write_config_changes

    primary = read_receipt(root).get("clients", {}).get("codex")
    if primary is None:
        return
    primary = Path(primary)
    path = existing_destination(root, primary)
    if path is None:
        return
    with config_locks((primary, path)):
        before = read_source(primary)
        expected = expected_entry("codex", str(current_version(root) / ".venv/bin/python"), root)
        steps = planned_writes(path, read_source(path), before, before, expected)
        write_config_changes(step for step in steps if step is not None)


def status(root: Path) -> dict | None:
    """Read current parity without writing or exposing TOML values."""
    try:
        path = destination(root)
        if path is None:
            return None
        data = read_source(path)
        if data is None:
            return {"status": "file_missing"}
        secondary = entry(data)
        if secondary is None:
            return {"status": "section_missing"}
        from .installation import read_receipt
        from .launchers import current_version
        from .registration import expected_entry

        primary_path = read_receipt(root).get("clients", {}).get("codex")
        expected = expected_entry("codex", str(current_version(root) / ".venv/bin/python"), root)
        if not matches_launcher(secondary, expected):
            return {"status": "launcher_mismatch"}
        if not primary_path:
            return {"status": "primary_unavailable"}
        primary = entry(read_source(Path(primary_path)))
        if primary is None or not matches_launcher(primary, expected):
            return {"status": "primary_unavailable"}
        matches = ("enabled_tools" in secondary and allowlist(secondary) == permitted(primary))
        private = stat.S_IMODE(path.stat().st_mode) == 0o600
        return {"status": "in_sync" if matches and private else "out_of_sync",
                "enabled_tools_match": "enabled_tools" in secondary and allowlist(secondary) == allowlist(primary),
                "private_mode": private}
    except (OSError, RuntimeError, ValueError):
        return {"status": "check_failed"}


def configure(root: Path, path: Path | None) -> None:
    from .installation import installation_lock, read_receipt

    with installation_lock(root):
        setting = root / SETTING
        before = read_source(setting)
        if path is None:
            if before is not None:
                setting.unlink()
            return
        validate_path(path)
        primary = read_receipt(root).get("clients", {}).get("codex")
        if primary is None or path.resolve() == Path(primary).resolve():
            raise RuntimeError("Select a distinct secondary config for the registered primary Codex")
        data = (json.dumps({"path": str(path)}) + "\n").encode()
        if data != before:
            atomic_write(setting, data, expected=before)
        try:
            synchronize(root)
        except BaseException:
            if data != before:
                if before is None:
                    setting.unlink()
                else:
                    atomic_write(setting, before, expected=data)
            raise
