import json
import platform
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from telegram_search_mcp.chat_drafts import DraftRequest, SetDraftRequest, current, result, set_draft, version
from telegram_search_mcp.outgoing import Outbox
from telegram_search_mcp.reply_quotes import native_quote, validate_quote
from telegram_search_mcp.wire import ServiceProtocolError, decode_result, encode_result, validate_request

SOURCE = "🧪 Первый вопрос?\nВторой вопрос: 12 700 $?"
QUOTE = "Второй вопрос: 12 700 $?"


def message(text=SOURCE, kind="messageText", entities=(), message_id=5):
    field = "text" if kind == "messageText" else "caption"
    return {"@type": "message", "id": message_id, "chat_id": 1, "content": {"@type": kind,
        field: {"@type": "formattedText", "text": text, "entities": list(entities)}}}


class Session:
    user_id = 9

    def __init__(self, target=None, echo=True):
        self.target, self.echo, self.calls, self.draft = target or message(), echo, [], None

    def get_chat(self, chat_id, timeout=None):
        return {"@type": "chat", "id": chat_id, "title": "Recipient", "type": {"@type": "chatTypePrivate"},
                "draft_message": self.draft}

    def request(self, payload, timeout=None):
        self.calls.append(payload)
        kind = payload["@type"]
        if kind == "getMessage":
            return self.target
        if kind == "getMessageProperties":
            return {"can_be_replied": True}
        if kind == "setChatDraftMessage":
            self.draft = payload["draft_message"]
            return {"@type": "ok"}
        assert kind == "sendMessage"
        reply_to = {"@type": "messageReplyToMessage", "message_id": 5, "quote": payload["reply_to"]["quote"]}
        return {"@type": "message", "id": 123, "chat_id": 1, "is_outgoing": True, "scheduling_state": None,
                "reply_to": reply_to if self.echo else None}

    def sent(self):
        return [p for p in self.calls if p["@type"] == "sendMessage"]


def prepare(box, session, quote=QUOTE, reply_id=5):
    ident = uuid.uuid4().hex
    return ident, box.prepare(session, draft_id=ident, recipient="1", text="Да", file_path=None,
                              reply_to_message_id=reply_id, reply_quote=quote)


@pytest.mark.parametrize("kind", ["messageText", "messageDocument"])
def test_quote_position_counts_utf16_units_in_text_and_captions(kind):
    quote = native_quote(message(kind=kind), QUOTE)
    assert quote["position"] == len(SOURCE[:SOURCE.index(QUOTE)]) + 1  # the emoji takes two units
    assert quote["text"] == {"@type": "formattedText", "text": QUOTE, "entities": []}


def test_quote_keeps_only_supported_overlapping_formatting():
    kinds = [(0, 5, "textEntityTypeBold"), (4, 4, "textEntityTypeItalic"), (6, 2, "textEntityTypeUrl")]
    entities = [{"@type": "textEntity", "offset": o, "length": n, "type": {"@type": k}} for o, n, k in kinds]
    quote = native_quote(message("aaaa bbbb", entities=entities), "bbbb")
    assert quote["text"]["entities"] == [
        {"@type": "textEntity", "offset": 0, "length": 3, "type": {"@type": "textEntityTypeItalic"}}]


@pytest.mark.parametrize("quote,reply_id,error", [
    ("", 5, "nonempty"), (" край", 5, "whitespace"), ("x" * 1025, 5, "1024"),
    ("🧪" * 513, 5, "1024"), ("\ud800", 5, "Unicode"), ("ok", None, "requires reply_to"),
])
def test_invalid_quotes_are_rejected(quote, reply_id, error):
    with pytest.raises(ValueError, match=error):
        validate_quote(quote, reply_id)


@pytest.mark.parametrize("text,error", [("другой текст", "verbatim"), (QUOTE + " / " + QUOTE, "more than once")])
def test_missing_or_ambiguous_fragment_is_never_prepared(tmp_path, text, error):
    session, box = Session(message(text)), Outbox(tmp_path / "outbox", 9)
    with pytest.raises(ValueError, match=error):
        prepare(box, session)
    assert not session.sent() and not any(p.is_dir() for p in box.directory.iterdir())


def test_message_without_text_cannot_be_quoted():
    with pytest.raises(ValueError, match="verbatim"):
        native_quote({"content": {"@type": "messageSticker"}}, "x")


def test_quote_is_sent_once_and_confirmed(tmp_path):
    session, box = Session(), Outbox(tmp_path / "outbox", 9)
    ident, prepared = prepare(box, session)
    assert prepared["reply_quote"] == QUOTE and not session.sent()
    sent = box.send(session, draft_id=ident)
    assert sent["status"] == "sent" and sent["detail"].endswith("; quote confirmed")
    assert session.sent()[0]["reply_to"]["quote"] == native_quote(message(), QUOTE)
    assert box.send(session, draft_id=ident) == sent and len(session.sent()) == 1
    with pytest.raises(ValueError, match="different content"):
        box.prepare(session, draft_id=ident, recipient="1", text="Да", file_path=None, reply_to_message_id=5)


def test_unconfirmed_quote_is_reported_without_a_resend(tmp_path):
    session, box = Session(echo=False), Outbox(tmp_path / "outbox", 9)
    ident, _ = prepare(box, session)
    sent = box.send(session, draft_id=ident)
    assert sent["status"] == "sent" and "did not confirm the quote" in sent["detail"]


def test_fragment_edited_away_before_sending_blocks_dispatch(tmp_path):
    session, box = Session(), Outbox(tmp_path / "outbox", 9)
    ident, _ = prepare(box, session)
    session.target = message("Уже исправила")
    with pytest.raises(ValueError, match="verbatim"):
        box.send(session, draft_id=ident)
    assert not session.sent()
    assert box.status(session, draft_id=ident)["status"] == "prepared"


def test_native_draft_stores_and_reads_the_quote(tmp_path):
    session = Session()
    request = SetDraftRequest(chat_id=1, operation_id=uuid.uuid4().hex, text="Да", expected_version=version(None),
                              reply_to_message_id=5, reply_quote=QUOTE, include_quote=True)
    written = set_draft(session, request, tmp_path / "ops")
    assert written["status"] == "stored" and written["reply_quote"]["value"] == QUOTE
    assert set_draft(session, request, tmp_path / "ops") == written
    read = DraftRequest(chat_id=1, include_quote=True)
    assert result(read, current(session, read))["reply_quote"]["value"] == QUOTE
    # Clients started before the update do not know this field and must not receive it.
    old = DraftRequest(chat_id=1)
    assert "reply_quote" not in encode_result("get_chat_draft", result(old, current(session, old)))


def test_plain_results_keep_the_shape_known_to_older_clients(tmp_path):
    session, box = Session(), Outbox(tmp_path / "outbox", 9)
    _, plain = prepare(box, session, quote=None)
    encoded = encode_result("prepare_message", plain, include_details=True)
    assert "reply_quote" not in encoded
    assert decode_result("prepare_message", encoded)["reply_quote"] is None
    _, quoted = prepare(box, session)
    assert encode_result("prepare_message", quoted, include_details=True)["reply_quote"] == QUOTE


def test_wire_checks_the_quote():
    def request(**extra):
        return validate_request({"protocol": 1, "id": uuid.uuid4().hex, "operation": "prepare_message", "timeout": 5.0,
            "params": {"draft_id": uuid.uuid4().hex, "recipient": "1", "text": "Да", "file_path": None, **extra}})
    assert request(reply_to_message_id=5, reply_quote=QUOTE)["params"]["reply_quote"] == QUOTE
    for extra in ({"reply_quote": QUOTE}, {"reply_to_message_id": 5, "reply_quote": 7}):
        with pytest.raises(ServiceProtocolError, match="reply_quote"):
            request(**extra)


def test_pinned_parser_reads_the_quote_without_authorization(tmp_path):
    if platform.system() == "Darwin" and platform.machine() == "x86_64":
        pytest.skip("Intel runtime is compiled by the installer")
    from test_outgoing_native import _DRIVER, bundled_candidates
    session, box = Session(), Outbox(tmp_path / "outbox", 9)
    ident, _ = prepare(box, session)
    box.send(session, draft_id=ident)
    log = tmp_path / "native.log"
    subprocess.run([sys.executable, "-I", "-c", _DRIVER, str(Path(__file__).resolve().parents[1] / "src")],
        input=json.dumps({"library": str(bundled_candidates()[0]), "log": str(log), "requests": session.sent()}),
        text=True, capture_output=True, timeout=20, check=True)
    parsed = log.read_text(encoding="utf-8")
    block = re.search(r"quote = inputTextQuote \{(.*?)position = (\d+)", parsed, re.S)
    assert block and QUOTE in block[1] and int(block[2]) == native_quote(message(), QUOTE)["position"]


@pytest.mark.parametrize("silent", [True, False])
def test_silent_flag_reaches_telegram_and_is_part_of_the_draft(tmp_path, silent):
    session, box, ident = Session(), Outbox(tmp_path / "outbox", 9), uuid.uuid4().hex
    params = dict(draft_id=ident, recipient="1", text="Да", file_path=None, reply_to_message_id=5, reply_quote=QUOTE)
    prepared = box.prepare(session, **params, silent=silent)
    assert prepared["silent"] is (silent or None)
    assert ("silent" in encode_result("prepare_message", prepared, include_details=True)) is silent
    with pytest.raises(ValueError, match="different content"):
        box.prepare(session, **params, silent=not silent)
    assert Outbox(box.directory, 9).send(session, draft_id=ident)["status"] == "sent"
    assert session.sent()[0]["options"]["disable_notification"] is silent
