"""Single-account MCP Events subscriptions and a persistent metadata-only delivery queue."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
from http.client import HTTPException
import json
import logging
import os
import secrets
import sqlite3
import time

from mcp.shared.exceptions import MCPError
from pydantic import Field

from . import dots_webhook
from .navigation import ChatId, Request
from .platform_support import ensure_private_dir, open_private_file

NAMES = ("telegram.message.received", "telegram.message.edited",
         "telegram.mention.received", "telegram.voice.received")
DAY = 86400
LOG = logging.getLogger(__name__)


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


class Filter(Request):
    chat_id: ChatId


class Delivery(Request):
    mode: str = Field(pattern="^webhook$")
    url: str = Field(max_length=2048)
    secret: str | None = Field(default=None, max_length=128, repr=False)


class Subscription(Request):
    name: str
    arguments: Filter
    delivery: Delivery
    ttlMs: int | None = Field(default=None, gt=0)
    cursor: str | None = None


def definitions(names=NAMES):
    return [{"name": name, "description": description, "delivery": ["webhook"],
             "inputSchema": Filter.model_json_schema(),
             "payloadSchema": {"type": "object", "additionalProperties": False,
                               "required": ["chat_id", "message_id", "message_type"],
                               "properties": {"chat_id": {"type": "integer"}, "message_id": {"type": "integer"},
                                              "message_type": {"type": "string"}}}}
            for name, description in zip(NAMES, ("Incoming message", "Edited incoming message",
                                                  "Incoming mention", "Incoming voice note"), strict=True) if name in names]


class Events:
    def __init__(self, directory, owner, authorize, *, names=NAMES, post=dots_webhook.post):
        self.names = frozenset(names)
        self.owner = owner
        self.authorize = authorize
        self.post = post
        ensure_private_dir(directory)
        path = directory / "events.sqlite"
        os.close(open_private_file(path))
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS subs(
              id TEXT PRIMARY KEY, name TEXT, chat INTEGER, url TEXT, secret TEXT, expires REAL,
              verified REAL, previous TEXT, rotate_until REAL);
            CREATE TABLE IF NOT EXISTS deliveries(
              sub TEXT REFERENCES subs(id) ON DELETE CASCADE, id TEXT, body TEXT, kind TEXT,
              attempts INTEGER DEFAULT 0, due REAL, PRIMARY KEY(sub,id));
            CREATE INDEX IF NOT EXISTS pending ON deliveries(due);
        """)
        self.lock = asyncio.Lock()

    def identity(self, p):
        if p.name not in NAMES:
            raise ValueError("Unknown Telegram event")
        dots_webhook.destination(p.delivery.url)
        return "sub_" + digest(self.owner, p.delivery.url, p.name, p.arguments.chat_id)

    async def subscribe(self, p):
        sid = self.identity(p)
        if p.name not in self.names:
            raise ValueError("This event is outside the local delegation policy")
        key = p.delivery.secret or ""
        dots_webhook.signing_key(key)
        await self.authorize(p.arguments.chat_id)
        async with self.lock:
            now = time.time()
            row = self.db.execute("SELECT * FROM subs WHERE id=? AND expires>?", (sid, now)).fetchone()
            fresh = row and row["verified"] + 300 > now and row["secret"] == key
            if not fresh:
                challenge = secrets.token_hex(32)
                try:
                    status, raw = await asyncio.to_thread(self.post, p.delivery.url, sid,
                        "msg_verification_" + secrets.token_hex(16),
                        {"type": "verification", "challenge": challenge}, [key])
                    echo = json.loads(raw).get("challenge") if 200 <= status < 300 and len(raw) <= 4096 else None
                    if not isinstance(echo, str) or not hmac.compare_digest(echo.encode(), challenge.encode()):
                        raise ValueError()
                except (ValueError, OSError, HTTPException, AttributeError) as exc:
                    reason = "timeout" if isinstance(exc, TimeoutError) else "challenge_failed"
                    raise MCPError(code=-32015, message="Callback verification failed", data={"reason": reason}) from None
            now = time.time()
            expires = now + min(DAY, p.ttlMs / 1000 if p.ttlMs else DAY)
            rotated = row and row["secret"] != key
            previous = row["secret"] if rotated else row["previous"] if row and row["rotate_until"] > now else None
            until = now + 300 if rotated else row["rotate_until"] if previous else 0
            with self.db:
                self.db.execute("DELETE FROM subs WHERE expires<=?", (now,))
                self.db.execute("""INSERT INTO subs VALUES (?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET secret=excluded.secret, expires=excluded.expires,
                    verified=excluded.verified, previous=excluded.previous, rotate_until=excluded.rotate_until""",
                    (sid, p.name, p.arguments.chat_id, p.delivery.url, key, expires,
                     row["verified"] if fresh else now, previous, until))
            LOG.info("Subscription active: %s (%s)", p.name, sid)
            return {"id": sid, "refreshBefore": iso(expires), "cursor": None, "truncated": False}

    async def unsubscribe(self, p):
        sid = self.identity(p)
        async with self.lock:
            with self.db:
                self.db.execute("DELETE FROM subs WHERE id=?", (sid,))
        LOG.info("Subscription removed: %s", sid)
        return {}

    def record(self, name, chat, mid, kind, stamp):
        event_id = "evt_" + digest(self.owner, name, chat, mid, stamp)
        body = json.dumps({"eventId": event_id, "name": name, "timestamp": iso(stamp), "cursor": None,
                           "data": {"chat_id": chat, "message_id": mid, "message_type": kind}})
        now = time.time()
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO deliveries(sub,id,body,kind,due)
                SELECT id,?,?,?,? FROM subs WHERE name=? AND chat=? AND expires>?""",
                (event_id, body, kind, now, name, chat, now))

    async def deliver_one(self):
        async with self.lock:
            now = time.time()
            with self.db:
                self.db.execute("DELETE FROM subs WHERE expires<=?", (now,))
                self.db.execute("UPDATE subs SET previous=NULL WHERE previous IS NOT NULL AND rotate_until<=?", (now,))
                self.db.execute("DELETE FROM deliveries WHERE due IS NULL AND json_extract(body,'$.timestamp')<?",
                                (iso(now - DAY),))
            row = self.db.execute("""SELECT s.*, d.id AS eid, body, kind, attempts FROM deliveries d
                JOIN subs s ON s.id=d.sub WHERE d.due<=? ORDER BY due LIMIT 1""", (now,)).fetchone()
            if row is None:
                return False
            try:
                await self.authorize(row["chat"], row["kind"])
                keys = [row["secret"]]
                if row["previous"] and row["rotate_until"] > time.time():
                    keys.append(row["previous"])
                if row["expires"] <= time.time():
                    return True
                status, _ = await asyncio.to_thread(self.post, row["url"], row["id"], row["eid"],
                                                    json.loads(row["body"]), keys)
            except ValueError:
                status = 403
            except (OSError, HTTPException, RuntimeError):
                status = 503
            attempts = row["attempts"] + 1
            retry = (status in (408, 425, 429) or status >= 500) and attempts < 7
            with self.db:
                if status == 410:
                    self.db.execute("DELETE FROM subs WHERE id=?", (row["id"],))
                else:
                    self.db.execute("UPDATE deliveries SET attempts=?,due=? WHERE sub=? AND id=?",
                                    (attempts, time.time() + 2**attempts if retry else None, row["id"], row["eid"]))
            LOG.info("Event %s attempt %s completed with status %s; retry=%s", row["eid"], attempts, status, retry)
            return True

    def source(self, event_id):
        row = self.db.execute("""SELECT body FROM deliveries JOIN subs ON sub=subs.id
            WHERE deliveries.id=? AND expires>? LIMIT 1""", (event_id, time.time())).fetchone()
        if row is None:
            raise ValueError("The event is outside an active subscription")
        return json.loads(row["body"])["data"]
