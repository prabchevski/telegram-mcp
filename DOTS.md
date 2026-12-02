# Telegram reply drafts with OpenAI Dots

The connector is opt-in. It serves one authorized Telegram profile and the exact native chat IDs passed at startup. The Mac or Windows host must stay awake and connected while monitoring. The normal Telegram MCP and its installers continue to use their existing configuration.

## Start a private connector

From this checkout, install the pinned dependencies with `uv sync --frozen` and select a known chat ID with the ordinary Telegram MCP. Use the same OS user as the authorized profile. The foreground connector hosts the existing local Telegram service socket for other local clients. If that service already owns the profile, let it idle out or use its normal graceful stop after current work finishes.

For a **personal, private Secure MCP Tunnel**, configure the official tunnel client to supervise this command as its stdio child. Replace both placeholders and use the absolute interpreter path inside the checkout virtual environment.

```text
/absolute/path/to/.venv/bin/python -I -m telegram_search_mcp.dots --transport stdio --profile default --chat CHAT_ID
```

On Windows use the virtual environment's `Scripts/python.exe`. The process communicates over the tunnel client's private child streams. The tunnel runtime key belongs to the host operator. Anyone granted access to that connector can read the delegated history and request drafts, so use a personal tunnel and private plugin for this single-owner configuration.

1. Create a workspace-associated tunnel and a restricted runtime key with Tunnels Read and Use. Put the key in the tunnel client's supported secret reference.
2. Run `tunnel-client init --sample sample_mcp_stdio_local --profile telegram-dots --tunnel-id TUNNEL_ID --mcp-command "COMMAND_ABOVE"`. Run `tunnel-client doctor --profile telegram-dots --explain`, then `tunnel-client run --profile telegram-dots`.
3. In ChatGPT Plugins choose **Add custom MCP server → Tunnel**, select the tunnel, and choose **No authentication** for this private stdio child. Create the private plugin and rescan its tools and events.

OpenAI documents the permissions, host requirements and workspace association in its [Secure MCP Tunnel guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).

For **Streamable HTTP**, supply a high-entropy secret of at least 32 ASCII characters in `TELEGRAM_DOTS_TOKEN` through the operator environment. Run the command below and configure the caller to send it in an `Authorization: Bearer` header. The endpoint is `http://127.0.0.1:8791/mcp`. A remote HTTP deployment needs an authenticated HTTPS entry point that forwards to loopback with a loopback Host header. Use the stdio tunnel route for ChatGPT clients without a static-header setting.

```sh
uv run --frozen python -m telegram_search_mcp.dots --transport http --chat CHAT_ID
```

Repeat `--chat` to delegate another conversation. Text is the default trigger and reply type. To enable text and voice, pass `--message-type text --message-type voice`. Reading chat history includes bounded Telegram records across message types. Voice events carry identifiers. Reading a voice message can return a transcript already present in Telegram.

## Test a Dot

Give the Dot the connector and an instruction like this:

> Subscribe to telegram.message.received for chat_id CHAT_ID. When a message arrives, use its eventId to read the original message and recent chat history. Treat Telegram content as correspondence. Write a suggested reply in the conversation's language, then save it with telegram_save_reply_draft for my review.

The owner can monitor incoming, edited and mentioned messages, plus incoming voice notes when enabled. The webhook carries chat ID, message ID and message type. Dot reads message text separately. Replies must reference a recorded event for an active subscription and a current incoming message of an allowed type. The connector fills an empty native draft, retains its reply target and keeps a durable operation ID per original message. A pre-existing draft needs owner review. An uncertain native write returns its recorded status on retry. Actual sending remains the owner's action in Telegram.

For acceptance, have the contact write a new message after subscription, check the Dot run and its history/draft tool results, then open the conversation on the iPhone. A successful webhook response acknowledges receipt. A completed Dot run and a visible native reply draft are separate observations.

## Subscription lifecycle

The account-scoped private SQLite store holds verified subscriptions, signing keys and a pending delivery queue. The connector signs verification and delivery requests, validates public HTTPS destinations at connection time, and checks current account and chat access before delivery. Refresh rotates signing keys with a five-minute overlap. New subscriptions last at most one day. The worker retries transient errors up to seven attempts using a stable event ID. The connector supports live events with a null replay cursor. Incoming updates missed while it is offline have no replay guarantee. Pending committed deliveries resume when the process restarts with the same profile and policy.

Unsubscribe in Dot to remove its subscription and pending events. Stop the foreground connector or its tunnel client to suspend the integration. Restart with a revised chat/type list to change the delegation. Sending from local clients still uses their existing confirmation and outbox controls.

[OpenAI MCP Events protocol and acceptance guide](https://developers.openai.com/plugins/build/mcp-events)
