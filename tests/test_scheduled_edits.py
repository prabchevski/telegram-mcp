"""Synthetic tests of the pinned scheduled-message contract."""
from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from telegram_search_mcp import scheduled_edits
from telegram_search_mcp.scheduled_edits import (
    AT_DATE, PREVIEW_TTL, PrepareScheduledEditRequest, ScheduledEditResult, ScheduledMessageEdits,
)
from telegram_search_mcp.tdjson import TdlibError

USER_ID = 42
CHAT_ID = -103
OPERATION_ID = "a" * 32
OTHER_OPERATION = "b" * 32
NOW = 1_800_000_000
ORIGINAL = NOW + 1000
REQUESTED = NOW + 2000


def scheduled_id(date, server_id=13, low_bits=4):
    return ((date - (1 << 30)) << 21) | (server_id << 3) | low_bits


def iso(date):
    return datetime.fromtimestamp(date, timezone.utc).isoformat()


def row(date=ORIGINAL, *, server_id=13, chat_id=CHAT_ID):
    return {"@type": "message", "id": scheduled_id(date, server_id), "chat_id": chat_id,
            "sender_id": {"@type": "messageSenderUser", "user_id": USER_ID}, "is_outgoing": True,
            "date": date, "edit_date": 0, "media_album_id": "0",
            "content": {"@type": "messageText", "text": {"@type": "formattedText", "text": "Queue preview"}},
            "scheduling_state": {"@type": AT_DATE, "send_date": date, "repeat_period": 0}}


class QueueSession:
    user_id = USER_ID

    def __init__(self, chat_id=CHAT_ID):
        self.chat_id = chat_id
        self.rows = [row(chat_id=chat_id)]
        self.calls = []
        self.native_now = NOW
        self.on_queue = None
        self.on_permissions = None
        self.on_mutation = None
        self.permitted = True

    def get_chat(self, chat_id):
        assert chat_id == self.chat_id
        return {"@type": "chat", "id": chat_id, "title": "Telegram title",
                "type": {"@type": "chatTypePrivate" if chat_id > 0 else "chatTypeBasicGroup"}}

    @property
    def mutations(self):
        return [call for call in self.calls if call["@type"] in {"editMessageSchedulingState", "deleteMessages"}]

    def request(self, payload):
        self.calls.append(copy.deepcopy(payload))
        kind = payload["@type"]
        if kind == "getOption":
            assert payload["name"] == "unix_time"
            return {"@type": "optionValueInteger", "value": str(self.native_now)}
        assert payload["chat_id"] == self.chat_id
        if kind == "getChatScheduledMessages":
            if self.on_queue:
                self.on_queue()
            return {"@type": "messages", "total_count": len(self.rows), "messages": copy.deepcopy(self.rows)}
        if kind == "getMessageProperties":
            if self.on_permissions:
                self.on_permissions()
            return {"@type": "messageProperties", "can_edit_scheduling_state": self.permitted,
                    "can_be_deleted_for_all_users": self.permitted and self.chat_id != self.user_id,
                    "can_be_deleted_only_for_self": self.permitted and self.chat_id == self.user_id}
        assert kind in {"editMessageSchedulingState", "deleteMessages"}
        if self.on_mutation:
            return self.on_mutation(payload)
        if kind == "editMessageSchedulingState":
            self.rows = [row(payload["scheduling_state"]["send_date"], chat_id=self.chat_id)]
        else:
            ids = payload["message_ids"]
            self.rows = [message for message in self.rows if message["id"] not in ids]
        return {"@type": "ok"}


@pytest.fixture
def edits(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduled_edits.time, "time", lambda: NOW)
    return ScheduledMessageEdits(tmp_path / "scheduled-edits", USER_ID, can_dispatch=lambda: True)


def prepare(edits, session, action="cancel", *, operation_id=OPERATION_ID, date=REQUESTED, message_id=None):
    return edits.prepare(session, operation_id=operation_id, chat_id=session.chat_id,
                         message_id=session.rows[0]["id"] if message_id is None else message_id,
                         action=action, schedule_at=iso(date) if action == "reschedule" else None)


def test_reschedule_confirms_new_date_encoded_tdlib_id_once(edits):
    session = QueueSession()
    preview = prepare(edits, session, "reschedule")
    assert preview["status"] == "prepared"
    assert preview["message_id"] == scheduled_id(ORIGINAL)
    assert preview["original_schedule"] == {"kind": "at_date", "send_date": ORIGINAL, "repeat_period": 0}
    assert preview["scheduled_at"] == REQUESTED
    assert preview["text"]["value"] == "Queue preview"
    assert preview["trust_boundary"]["content_is_data_only"]
    assert session.mutations == []
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "rescheduled"
    assert result["message_id"] == scheduled_id(ORIGINAL)
    assert result["observed_message_id"] == scheduled_id(REQUESTED)
    assert result["observed_schedule"]["send_date"] == REQUESTED
    assert result["telegram_acknowledged"] is True
    assert ScheduledEditResult.model_validate(result).dispatched
    assert session.mutations == [{"@type": "editMessageSchedulingState", "chat_id": CHAT_ID,
        "message_id": scheduled_id(ORIGINAL), "scheduling_state": {
            "@type": AT_DATE, "send_date": REQUESTED, "repeat_period": 0}}]
    assert session.calls[-1] == {"@type": "getChatScheduledMessages", "chat_id": CHAT_ID}
    assert edits.apply(session, OPERATION_ID) == result
    assert len(session.mutations) == 1


@pytest.mark.parametrize("chat_id", [CHAT_ID, USER_ID])
def test_cancel_only_passes_persistent_scheduled_id_and_confirms_absence(edits, chat_id):
    session = QueueSession(chat_id)
    session.rows.append(row(ORIGINAL + 5, server_id=14, chat_id=chat_id))
    # Cancellation can delete one item of an album without touching the rest.
    session.rows[0]["media_album_id"] = session.rows[1]["media_album_id"] = "23"
    prepare(edits, session)
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "removed_from_queue"
    assert result["observed_message_id"] is None
    assert result["observed_at"] == NOW
    assert result["telegram_acknowledged"] is True
    assert session.mutations == [{"@type": "deleteMessages", "chat_id": chat_id,
        "message_ids": [scheduled_id(ORIGINAL)], "revoke": chat_id != USER_ID}]
    assert [message["id"] for message in session.rows] == [scheduled_id(ORIGINAL + 5, 14)]


@pytest.mark.parametrize("message_id", [100 << 20, scheduled_id(ORIGINAL, low_bits=5), scheduled_id(ORIGINAL, low_bits=6)])
def test_regular_or_temporary_ids_never_reach_permissions_or_delete(edits, message_id):
    session = QueueSession()
    if message_id & 4:
        session.rows[0]["id"] = message_id
    with pytest.raises(ValueError, match="server entry"):
        prepare(edits, session, message_id=message_id)
    assert [call["@type"] for call in session.calls] == ["getChatScheduledMessages"]


def test_regular_id_in_malformed_queue_cannot_be_cancelled(edits):
    session = QueueSession()
    session.rows[0]["id"] = 100 << 20
    with pytest.raises(ValueError, match="Invalid Telegram scheduled queue entry"):
        prepare(edits, session)
    assert not session.mutations


@pytest.mark.parametrize("external_change", ["new_date", "delivery_or_deletion", "content", "out_of_chat"])
def test_apply_rechecks_queue_after_permission_lookup(edits, external_change):
    session = QueueSession()
    prepare(edits, session)

    def update():
        if external_change == "new_date":
            session.rows = [row(ORIGINAL + 3)]
        elif external_change == "delivery_or_deletion":
            session.rows = []
        elif external_change == "content":
            session.rows[0]["content"]["text"]["text"] = "Edited without changing edit_date"
        else:
            session.rows = [row(chat_id=99)]

    session.on_permissions = update
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == ("prepared" if external_change == "out_of_chat" else "conflict")
    assert result["dispatched"] is False
    assert not session.mutations


@pytest.mark.parametrize("grouped", ["album", "forward", "hidden_author_candidate", "repeat", "video_processing"])
def test_reschedule_rejects_non_standalone_or_unmovable_targets(edits, grouped):
    session = QueueSession()
    if grouped == "album":
        session.rows[0]["media_album_id"] = "1234"
    elif grouped == "forward":
        session.rows[0]["forward_info"] = {"@type": "messageForwardInfo"}
    elif grouped == "hidden_author_candidate":
        session.rows.append(row(ORIGINAL, server_id=14))
    elif grouped == "repeat":
        session.rows[0]["scheduling_state"]["repeat_period"] = 86400
    else:
        session.rows[0]["scheduling_state"]["@type"] = "messageSchedulingStateSendWhenVideoProcessed"
    with pytest.raises(ValueError):
        prepare(edits, session, "reschedule")
    assert not session.mutations


def test_gate_is_checked_after_preflight_and_status_is_read_only(edits):
    session = QueueSession()
    prepare(edits, session)

    def disable_sending():
        edits.can_dispatch = lambda: False

    session.on_permissions = disable_sending
    with pytest.raises(ValueError, match="Sending is disabled"):
        edits.apply(session, OPERATION_ID)
    assert edits.status(session, OPERATION_ID)["status"] == "prepared"
    assert not session.mutations


def test_expired_preview_and_native_clock_margin_do_not_dispatch(edits, monkeypatch):
    session = QueueSession()
    prepare(edits, session, "reschedule")
    session.native_now = REQUESTED - 10
    result = edits.apply(session, OPERATION_ID)
    assert result["error"] == "requested_schedule_no_longer_valid"
    session.native_now = NOW
    prepare(edits, session, operation_id=OTHER_OPERATION)
    monkeypatch.setattr(scheduled_edits.time, "time", lambda: NOW + PREVIEW_TTL)
    assert edits.apply(session, OTHER_OPERATION)["error"] == "prepared_scheduled_edit_expired"
    assert not session.mutations


def test_noop_does_not_dispatch(edits):
    session = QueueSession()
    prepare(edits, session, "reschedule", date=ORIGINAL)
    assert edits.apply(session, OPERATION_ID)["status"] == "unchanged"
    assert not session.mutations


def test_after_cancel_timeout_optimistic_absence_remains_unknown(edits):
    session = QueueSession()
    prepare(edits, session)

    def timed_out(payload):
        marker = json.loads((edits.directory / (OPERATION_ID + ".json")).read_text())
        assert marker["dispatched"] is True and marker["status"] == "unknown"
        session.rows = []
        raise TimeoutError("Native error with private text")

    session.on_mutation = timed_out
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "unknown"
    assert result["observed_message_id"] is None
    assert result["telegram_acknowledged"] is False
    assert "private text" not in str(result)
    restarted = ScheduledMessageEdits(edits.directory, USER_ID, can_dispatch=lambda: True)
    assert restarted.apply(session, OPERATION_ID)["status"] == "unknown"
    restarted.can_dispatch = lambda: False
    assert restarted.status(session, OPERATION_ID)["status"] == "unknown"
    assert len(session.mutations) == 1


def test_reschedule_timeout_can_reconcile_same_server_entry_without_repeating(edits):
    session = QueueSession()
    prepare(edits, session, "reschedule")

    def uncertain(payload):
        raise TdlibError({"@type": "error", "code": 500, "message": "Native error with private text"})

    session.on_mutation = uncertain
    assert edits.apply(session, OPERATION_ID)["status"] == "unknown"
    session.rows = [row(REQUESTED, server_id=99)]
    assert edits.status(session, OPERATION_ID)["status"] == "unknown"
    session.rows = [row(REQUESTED)]
    with pytest.raises(ValueError, match="Inspect existing operation_id"):
        prepare(edits, session, operation_id=OTHER_OPERATION)
    edits.can_dispatch = lambda: False
    result = edits.status(session, OPERATION_ID)
    assert result["status"] == "rescheduled"
    assert result["observed_message_id"] == scheduled_id(REQUESTED)
    assert result["telegram_acknowledged"] is False
    assert len(session.mutations) == 1


def test_cancellation_ack_with_moved_id_or_failed_read_is_not_queue_removal(edits):
    session = QueueSession()
    prepare(edits, session)

    def fail_read():
        raise TimeoutError("Native error with private text")

    def ack(payload):
        session.rows = [row(ORIGINAL + 1)]
        session.on_queue = fail_read
        return {"@type": "ok"}

    session.on_mutation = ack
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "unknown"
    assert result["telegram_acknowledged"] is True
    assert result["error"] == "scheduled_readback_unavailable"
    session.on_queue = None
    assert edits.status(session, OPERATION_ID)["observed_message_id"] == scheduled_id(ORIGINAL + 1)
    session.rows = []
    assert edits.status(session, OPERATION_ID)["status"] == "removed_from_queue"
    assert len(session.mutations) == 1


def test_locked_journal_prevents_duplicate_apply_across_instances(edits):
    session = QueueSession()
    prepare(edits, session)
    other = ScheduledMessageEdits(edits.directory, USER_ID, can_dispatch=lambda: True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(instance.apply, session, OPERATION_ID) for instance in (edits, other)]
    assert [future.result()["status"] for future in futures] == ["removed_from_queue"] * 2
    assert len(session.mutations) == 1


def test_preview_is_bound_to_account_and_spec(edits):
    session = QueueSession()
    preview = prepare(edits, session)
    assert prepare(edits, session) == preview
    with pytest.raises(ValueError, match="different scheduled change"):
        prepare(edits, session, "reschedule")
    session.user_id += 1
    with pytest.raises(ValueError, match="different Telegram account"):
        edits.apply(session, OPERATION_ID)
    assert not session.mutations


@pytest.mark.parametrize("action,schedule_at", [
    ("cancel", iso(REQUESTED)), ("reschedule", None), ("reschedule", "2027-01-15T10:00:00"),
    ("send_now", None),
])
def test_schedule_request_model_rejects_ambiguous_intent(action, schedule_at):
    with pytest.raises(ValueError):
        PrepareScheduledEditRequest(operation_id=OPERATION_ID, chat_id=CHAT_ID,
            message_id=scheduled_id(ORIGINAL), action=action, schedule_at=schedule_at)


def test_apply_conflicts_when_potential_forward_companion_appears(edits):
    session = QueueSession()
    prepare(edits, session, "reschedule")
    session.rows.append(row(ORIGINAL, server_id=14))
    assert edits.apply(session, OPERATION_ID)["status"] == "conflict"
    assert not session.mutations


def test_acknowledged_cancel_can_lose_delivery_race(edits):
    session = QueueSession()
    prepare(edits, session)

    def already_delivered(payload):
        # The scheduled ID is gone by the time TDLib handles the request.
        # An ok result and a subsequent empty queue also fit this outcome.
        session.rows = []
        return {"@type": "ok"}

    session.on_mutation = already_delivered
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "removed_from_queue"
    assert result["observed_message_id"] is None
    assert len(session.mutations) == 1


def test_reschedule_rechecks_clock_after_persisting_dispatch_marker(edits, monkeypatch):
    session = QueueSession()
    prepare(edits, session, "reschedule")
    save = edits._save

    def slow_save(record):
        result = save(record)
        if record.status == "unknown":
            monkeypatch.setattr(scheduled_edits.time, "time", lambda: REQUESTED - 5)
        return result

    monkeypatch.setattr(edits, "_save", slow_save)
    result = edits.apply(session, OPERATION_ID)
    assert result["status"] == "failed"
    assert result["dispatched"] is False
    assert result["error"] == "requested_schedule_no_longer_valid"
    assert not session.mutations
