"""Preserve sanitized service diagnostics at the SDK 2.4 tool boundary."""
from functools import wraps

from mcp.server.mcpserver.exceptions import ToolError

from .diagnostics import DETAILS, _FORMATTED, _SAFE_DETAILS
from .service_client import SharedTelegramBackend


def diagnostic_backend(backend):
    if not isinstance(backend, SharedTelegramBackend):
        return backend
    return _ToolBackend(backend)


class _ToolBackend:
    def __init__(self, backend):
        self._backend = backend

    def __getattr__(self, name):
        method = getattr(self._backend, name)

        @wraps(method)
        async def invoke(*args, **kwargs):
            try:
                return await method(*args, **kwargs)
            except Exception as exc:
                operation = getattr(exc, "_telegram_diagnostic", None)
                match = _FORMATTED.match(str(exc)) if operation else None
                if not match or match[1] != operation or match[2] not in DETAILS:
                    raise
                # Never surface raw exception tails, even from a legacy service.
                detail = str(exc)[match.end():]
                if detail not in _SAFE_DETAILS.values():
                    detail = DETAILS[match[2]]
                if operation in {"send_message", "apply_checklist_edit", "apply_poll_edit",
                                 "edit_message", "apply_scheduled_message_change", "upgrade_group"}:
                    detail += " Check the original operation status before any retry."
                raise ToolError(match[0] + detail) from None
        return invoke
