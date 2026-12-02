import asyncio
from contextlib import asynccontextmanager
import base64
import hashlib
import hmac
import json
import socket
import threading
import time
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from telegram_search_mcp import dots_webhook
from telegram_search_mcp.dots import make_app
from telegram_search_mcp.dots_events import Events, NAMES, Subscription
from telegram_search_mcp.dots_telegram import Delegation

TOKEN = "a" * 40
KEY = "whsec_" + base64.b64encode(b"a" * 32).decode()


class Session:
    user_id = 17
    state = {"@type": "authorizationStateReady"}
    def __init__(self):
        self.client = SimpleNamespace(add_update_handler=lambda handler: setattr(self, "update", handler))
        self.msg = {"chat_id": 41, "id": 1024, "date": int(time.time()), "is_outgoing": False,
                    "content": {"@type": "messageText", "text": {"text": "Question"}}}
        self.saved = None
        self.writes = 0

    def get_chat(self, chat, timeout=1):
        return {"id": chat, "title": "Test", "type": {"@type": "chatTypePrivate"}, "draft_message": self.saved}

    def request(self, req, timeout=1):
        if req["@type"] == "getChatHistory":
            return {"messages": [] if req["from_message_id"] else [self.msg]}
        if req["@type"] == "getMessage":
            return self.msg
        if req["@type"] == "getMessageProperties":
            return {"can_be_replied": True}
        assert req["@type"] == "setChatDraftMessage"
        self.saved = req["draft_message"]
        self.writes += 1
        return {"@type": "ok"}


def params(name=NAMES[0], **extra):
    return {"name": name, "arguments": {"chat_id": 41}, "delivery": {
        "mode": "webhook", "url": "https://receiver.example/hook", "secret": KEY}, **extra}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    sess = Session()
    policy = SimpleNamespace(expected_user_id=sess.user_id)
    monkeypatch.setattr("telegram_search_mcp.dots_telegram.Policy.load", lambda _: policy)
    backend = SimpleNamespace(_operation_lock=threading.Lock(), profile="test", _ready=lambda _: sess,
                              _verify_profile=lambda p, s: None)
    delegate = Delegation(backend, sess.user_id, [41], ["messageText", "messageVoiceNote"], tmp_path / "draft")
    posted = []
    def post(url, sub, eid, body, keys):
        posted.append(body)
        return 200, json.dumps({"challenge": body.get("challenge")}).encode()
    events = Events(tmp_path / "store", sess.user_id, delegate.authorize, post=post)
    yield sess, delegate, events, posted
    events.db.close()


@pytest.mark.asyncio
async def test_http_tdlib_to_native_draft(setup):
    sess, delegate, events, posted = setup
    app = make_app(delegate, events, TOKEN)
    headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + TOKEN,
               "MCP-Protocol-Version": "2025-11-25"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8791") as cli:
        # The SDK mounts its session manager on the Starlette app lifespan.
        async with lifespan(app):
            async def rpc(method, args=None):
                r = await cli.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method,
                                                                  "params": args or {}})
                assert r.status_code == 200, r.text
                return r.json()
            async def tool(name, args):
                return (await rpc("tools/call", {"name": name, "arguments": args}))["result"]
            assert (await cli.post("/mcp")).status_code == 401
            init = await rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                            "clientInfo": {"name": "fixture", "version": "1"}})
            assert init["result"]["capabilities"]["events"] == {}
            from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY
            modern = "2026-07-28"
            for method in ("server/discover", "events/list", "events/subscribe"):
                meta = {PROTOCOL_VERSION_META_KEY: modern, CLIENT_CAPABILITIES_META_KEY: {}}
                args = params() if method == "events/subscribe" else {}
                response = await cli.post("/mcp", headers={**headers, "MCP-Protocol-Version": modern,
                    "Mcp-Method": method}, json={"jsonrpc": "2.0", "id": 2, "method": method,
                                                 "params": {"_meta": meta, **args}})
                modern_result = response.json()["result"]
                if method == "server/discover":
                    assert modern_result["capabilities"]["events"] == {}
                if method == "events/list":
                    assert len(modern_result["events"]) == 4
            assert {e["name"] for e in (await rpc("events/list"))["result"]["events"]} == set(NAMES)
            tools = {t["name"] for t in (await rpc("tools/list"))["result"]["tools"]}
            assert tools == {"telegram_get_chat_history", "telegram_get_event_message", "telegram_save_reply_draft"}
            sub = (await rpc("events/subscribe", params()))["result"]
            assert sub["id"] == (await rpc("events/subscribe", params()))["result"]["id"]
            assert len(posted) == 1
            delegate.listen(asyncio.get_running_loop(), events, asyncio.Queue())
            for msg in [dict(sess.msg, chat_id=42), dict(sess.msg, is_outgoing=True), sess.msg, sess.msg]:
                sess.update({"@type": "updateNewMessage", "message": msg})
            await asyncio.sleep(0)
            assert await events.deliver_one()
            assert not await events.deliver_one()
            evt = posted[-1]
            assert evt["data"] == {"chat_id": 41, "message_id": 1024, "message_type": "messageText"}
            assert "Question" not in json.dumps(evt)
            hist = await tool("telegram_get_chat_history", {"chat_id": 41, "limit": 1})
            assert "Question" in hist["content"][0]["text"]
            assert (await tool("telegram_get_chat_history", {"chat_id": 42}))["isError"]
            ref = {"event_id": evt["eventId"]}
            assert "Question" in (await tool("telegram_get_event_message", ref))["content"][0]["text"]
            draft = dict(ref, text="A reply")
            sess.saved = {"existing": True}
            assert (await tool("telegram_save_reply_draft", draft))["isError"]
            sess.saved = None
            for _ in range(2):
                reply = await tool("telegram_save_reply_draft", draft)
                assert json.loads(reply["content"][0]["text"])["status"] == "stored"
            assert sess.writes == 1 and sess.saved["reply_to"]["message_id"] == 1024
            assert "error" in await rpc("tools/call", {"name": "telegram_send_message", "arguments": {}})
            assert "result" in await rpc("events/unsubscribe", params())
            assert (await tool("telegram_save_reply_draft", draft))["isError"]


@asynccontextmanager
async def lifespan(app):
    incoming = asyncio.Queue()
    outgoing = asyncio.Queue()
    task = asyncio.create_task(app({"type": "lifespan", "state": {}}, incoming.get, outgoing.put))
    await incoming.put({"type": "lifespan.startup"})
    assert (await outgoing.get())["type"] == "lifespan.startup.complete"
    try:
        yield
    finally:
        await incoming.put({"type": "lifespan.shutdown"})
        await task


@pytest.mark.asyncio
async def test_challenge_restart_rotation_retry_and_expiry(setup, tmp_path):
    sess, delegate, events, posted = setup
    p = Subscription.model_validate(params())
    original = events.post
    events.post = lambda *a: (200, b'{}')
    from mcp.shared.exceptions import MCPError
    with pytest.raises(MCPError) as err:
        await events.subscribe(p)
    assert err.value.code == -32015
    events.post = original
    sub = await events.subscribe(p)
    events.record(NAMES[0], 41, 5, "messageText", int(time.time()))
    reopened = Events(tmp_path / "store", sess.user_id, delegate.authorize)
    try:
        calls = []
        def retry(url, sub, eid, body, keys):
            calls.append((eid, keys))
            return (200, json.dumps({"challenge": body["challenge"]}).encode()) if "challenge" in body else (503, b"")
        reopened.post = retry
        p.delivery.secret = "whsec_" + base64.b64encode(b"b" * 32).decode()
        assert (await reopened.subscribe(p))["id"] == sub["id"]
        assert await reopened.deliver_one()
        assert calls[-1][1] == [p.delivery.secret, KEY]
        assert not await reopened.deliver_one()
        reopened.db.execute("UPDATE deliveries SET due=0")
        assert await reopened.deliver_one() and calls[-1] == calls[-2]
        reopened.db.execute("UPDATE subs SET expires=0")
        assert not await reopened.deliver_one()
    finally:
        reopened.db.close()


def test_webhook_signs_exact_bytes_and_blocks_nonpublic_dns(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 0, "", ("127.0.0.1", 443))])
    with pytest.raises(ValueError, match="public"):
        dots_webhook.post("https://example.com/hook", "s", "e", {}, [KEY])
    for url in ("http://example.com", "https://user@example.com", "https://example.com/#fragment"):
        with pytest.raises(ValueError):
            dots_webhook.destination(url)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 0, "", ("1.1.1.1", 443))])
    class Sock:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def settimeout(self, t): pass
        def connect(self, address): assert address == ("1.1.1.1", 443)
    def wrap(sock, server_hostname):
        assert server_hostname == "example.com"
        return sock
    def request(method, path, body, headers):
        assert method == "POST" and path == "/hook?q=1"
        sig = hmac.digest(b"a" * 32, f"e.{headers['webhook-timestamp']}.".encode() + body, hashlib.sha256)
        assert headers["webhook-signature"] == "v1," + base64.b64encode(sig).decode()
    monkeypatch.setattr(socket, "socket", lambda *a: Sock())
    monkeypatch.setattr(dots_webhook.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=wrap))
    monkeypatch.setattr(dots_webhook, "HTTPSConnection", lambda *a, **k: SimpleNamespace(
        request=request, getresponse=lambda: SimpleNamespace(status=302, read=lambda n: b""), close=lambda: None))
    assert dots_webhook.post("https://example.com/hook?q=1", "s", "e", {"eventId": "e"}, [KEY])[0] == 302


@pytest.mark.asyncio
async def test_mentions_voice_and_incoming_edits(setup):
    sess, delegate, events, posted = setup
    for name in NAMES:
        await events.subscribe(Subscription.model_validate(params(name)))
    edits = asyncio.Queue()
    delegate.listen(asyncio.get_running_loop(), events, edits)
    sess.msg.update(content={"@type": "messageVoiceNote"}, contains_unread_mention=True)
    sess.update({"@type": "updateNewMessage", "message": sess.msg})
    sess.update({"@type": "updateMessageEdited", "chat_id": 41, "message_id": 1024, "edit_date": sess.msg["date"]})
    task = asyncio.create_task(delegate.consume_edits(edits, events))
    try:
        async with asyncio.timeout(3):
            while events.db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] != 4:
                await asyncio.sleep(.01)
        while await events.deliver_one():
            pass
        assert {obj["name"] for obj in posted if "eventId" in obj} == set(NAMES)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_revoke_after_queue_and_terminal_callback(setup):
    sess, delegate, events, posted = setup
    await events.subscribe(Subscription.model_validate(params()))
    events.record(NAMES[0], 41, 5, "messageText", int(time.time()))
    sess.state = {"@type": "authorizationStateClosed"}
    assert await events.deliver_one()
    assert len(posted) == 1
    assert not await events.deliver_one()
    sess.state = {"@type": "authorizationStateReady"}
    events.post = lambda *args: (410, b"")
    events.record(NAMES[0], 41, 6, "messageText", int(time.time()))
    assert await events.deliver_one()
    assert not events.db.execute("SELECT * FROM subs").fetchall()


@pytest.mark.asyncio
async def test_tunnel_stdio_discovers_events():
    import sys
    # Exercise SDK framing across real OS pipes, without opening a native profile.
    script = """
import asyncio
from types import SimpleNamespace
from telegram_search_mcp.dots import make_server, serve_stdio
from telegram_search_mcp.dots_events import NAMES
async def unused(*args):
    raise AssertionError("only discovery is used")
events = SimpleNamespace(names=NAMES, subscribe=unused, unsubscribe=unused)
asyncio.run(serve_stdio(make_server(None, events)))
"""
    child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", script,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async def rpc(method, args, index):
            child.stdin.write((json.dumps({"jsonrpc": "2.0", "method": method, "id": index, "params": args}) + "\n").encode())
            await child.stdin.drain()
            return json.loads(await asyncio.wait_for(child.stdout.readline(), 10))["result"]
        init = await rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                        "clientInfo": {"name": "stub", "version": "1"}}, 1)
        assert init["capabilities"]["events"] == {}
        child.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        assert len((await rpc("events/list", {}, 2))["events"]) == 4
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 5)
        except TimeoutError:
            child.kill()
            await child.wait()
