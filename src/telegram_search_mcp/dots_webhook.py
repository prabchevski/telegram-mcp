"""Standard Webhooks over HTTPS to a validated, pinned public address."""
from __future__ import annotations

import base64
import hashlib
import hmac
from http.client import HTTPSConnection
import ipaddress
import json
import socket
import ssl
import time
from urllib.parse import urlsplit


def signing_key(secret: str) -> bytes:
    if not secret.startswith("whsec_"):
        raise ValueError("Invalid webhook signing secret")
    key = base64.b64decode(secret[6:], validate=True)
    if not 24 <= len(key) <= 64:
        raise ValueError("Invalid webhook signing key length")
    return key


def destination(url: str):
    target = urlsplit(url)
    if (target.scheme != "https" or not target.hostname or target.username is not None
            or target.password is not None or target.fragment or target.port not in (443, None)
            or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
        raise ValueError("Expected an HTTPS callback on port 443")
    return target


def post(url: str, subscription_id: str, webhook_id: str, payload: dict, secrets: list[str]):
    target = destination(url)
    addresses = socket.getaddrinfo(target.hostname, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if (not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None)
                or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None)
                or ip in ipaddress.ip_network("64:ff9b::/96")):
            raise ValueError("Callback must resolve to public addresses")
    if not addresses:
        raise OSError("Callback has no addresses")
    family, kind, proto, _, address = addresses[0]
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    timestamp = str(int(time.time()))
    signed = f"{webhook_id}.{timestamp}.".encode() + body
    signatures = ["v1," + base64.b64encode(hmac.digest(signing_key(key), signed, hashlib.sha256)).decode()
                  for key in secrets]
    context = ssl.create_default_context()
    conn = HTTPSConnection(target.hostname, timeout=6, context=context)
    try:
        # Keep the verified numeric peer through TCP connect, with the original
        # hostname for SNI, certificate verification and the HTTP Host field.
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(6)
            sock.connect(address)
            conn.sock = context.wrap_socket(sock, server_hostname=target.hostname)
            conn.request("POST", (target.path or "/") + ("?" + target.query if target.query else ""),
                         body=body, headers={"Content-Type": "application/json", "webhook-id": webhook_id,
                         "webhook-timestamp": timestamp, "webhook-signature": " ".join(signatures),
                         "X-MCP-Subscription-Id": subscription_id})
            response = conn.getresponse()
            return response.status, response.read(4097)
    finally:
        conn.close()
