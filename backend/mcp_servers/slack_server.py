"""
Slack MCP server — exposes search_slack, get_slack_thread, list_unread_slack as MCP tools.
Run standalone: python -m backend.mcp_servers.slack_server

Note: Uses a bot token (xoxb-). Slack's search.messages API requires a user token,
so search_slack is implemented via conversations.history with client-side filtering.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_API_BASE = "https://slack.com/api"

mcp = FastMCP("slack")

# Maximum channels to search/scan to keep API calls bounded
_SEARCH_CHANNEL_LIMIT = 10
_HISTORY_MSG_LIMIT = 100


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
        "Content-Type": "application/json; charset=utf-8",
    }


def _configured() -> bool:
    return bool(SLACK_BOT_TOKEN)


def _check_ok(payload: dict) -> str | None:
    """Return an error string if the Slack response indicates failure, else None."""
    if not payload.get("ok"):
        error = payload.get("error", "unknown_error")
        needed = payload.get("needed", "")
        if error == "missing_scope":
            return f"Error: Bot token is missing required Slack scope '{needed}'."
        if error == "invalid_auth":
            return "Error: Slack authentication failed — check SLACK_BOT_TOKEN."
        if error == "ratelimited":
            return "Error: Slack rate limit exceeded — please retry shortly."
        if error == "channel_not_found":
            return "Error: Slack channel not found — check the channel ID."
        return f"Error: Slack API error '{error}'."
    return None


async def _get_channels(client: httpx.AsyncClient) -> list[dict]:
    """Fetch all public + private channels the bot has joined, handling cursor pagination."""
    channels: list[dict] = []
    cursor: str = ""

    while True:
        params: dict[str, Any] = {
            "exclude_archived": "true",
            "types": "public_channel,private_channel",
            "limit": 200,
        }
        if cursor:
            params["cursor"] = cursor

        resp = await client.get(
            f"{SLACK_API_BASE}/conversations.list",
            headers=_headers(),
            params=params,
        )
        resp.raise_for_status()
        payload = resp.json()

        err = _check_ok(payload)
        if err:
            logger.warning("_get_channels: %s", err)
            break

        channels.extend(payload.get("channels", []))

        next_cursor = payload.get("response_metadata", {}).get("next_cursor", "")
        if not next_cursor:
            break
        cursor = next_cursor

    return channels


async def _get_channel_history(
    client: httpx.AsyncClient,
    channel_id: str,
    oldest: str = "",
    limit: int = _HISTORY_MSG_LIMIT,
) -> list[dict]:
    """Fetch recent messages from a channel. oldest is a Unix timestamp string."""
    params: dict[str, Any] = {"channel": channel_id, "limit": limit}
    if oldest:
        params["oldest"] = oldest

    resp = await client.get(
        f"{SLACK_API_BASE}/conversations.history",
        headers=_headers(),
        params=params,
    )
    resp.raise_for_status()
    payload = resp.json()

    err = _check_ok(payload)
    if err:
        logger.debug("_get_channel_history channel=%s err=%s", channel_id, err)
        return []

    return payload.get("messages", [])


def _format_message(msg: dict, channel_name: str = "") -> str:
    ts = msg.get("ts", "")
    user = msg.get("user") or msg.get("bot_id") or msg.get("username", "unknown")
    text = msg.get("text", "").strip()
    reply_count = msg.get("reply_count", 0)

    try:
        dt = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, TypeError):
        dt = ts

    channel_part = f"#{channel_name}  " if channel_name else ""
    thread_part = f"  [{reply_count} replies]" if reply_count else ""
    return f"{channel_part}{dt}  @{user}: {text}{thread_part}"


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def search_slack(query: str) -> str:
    """
    Search for messages containing the given text across Slack channels the bot has joined.

    Searches through recent message history of up to 10 channels and returns all
    messages that contain the query string (case-insensitive). Each result shows
    the channel, timestamp, sender, message text, and thread reply count.

    Note: This uses channel history rather than Slack's native search API, which
    requires a user token. For best results, keep queries concise.

    Args:
        query: The text to search for in Slack messages.
    """
    if not _configured():
        return "Error: SLACK_BOT_TOKEN is not configured."

    query_lower = query.lower()
    results: list[str] = []

    # oldest = 30 days ago expressed as a Unix timestamp string
    oldest_ts = str(
        (datetime.now(tz=timezone.utc) - timedelta(days=30)).timestamp()
    )

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            channels = await _get_channels(client)
            if not channels:
                return "Error: Could not retrieve Slack channels — check bot permissions."

            # Sort by most recently active, cap at limit
            channels_to_search = channels[:_SEARCH_CHANNEL_LIMIT]

            for ch in channels_to_search:
                ch_id = ch.get("id", "")
                ch_name = ch.get("name", ch_id)

                messages = await _get_channel_history(
                    client, ch_id, oldest=oldest_ts, limit=_HISTORY_MSG_LIMIT
                )

                for msg in messages:
                    text = msg.get("text", "")
                    if query_lower in text.lower():
                        results.append(_format_message(msg, ch_name))

                logger.debug(
                    "search_slack channel=#%s messages=%d hits=%d",
                    ch_name, len(messages), len(results),
                )

    except httpx.HTTPStatusError as exc:
        logger.error("search_slack HTTP error: %s", exc)
        return f"Error: Slack API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("search_slack request error: %s", exc)
        return f"Error: Could not reach Slack API — {exc}."

    if not results:
        return f"No Slack messages found containing '{query}' in the last 30 days."

    return (
        f"Found {len(results)} message(s) containing '{query}':\n\n"
        + "\n".join(results)
    )


@mcp.tool()
async def get_slack_thread(channel: str, thread_ts: str) -> str:
    """
    Retrieve all messages in a Slack thread.

    Returns the root message and all replies in chronological order, showing
    the sender, timestamp, and text for each message.

    Args:
        channel:   The Slack channel ID (e.g. C01234ABCDE) containing the thread.
        thread_ts: The timestamp of the root (parent) message, e.g. "1699999999.123456".
                   This appears in Slack message permalinks and search results.
    """
    if not _configured():
        return "Error: SLACK_BOT_TOKEN is not configured."

    messages: list[str] = []
    cursor: str = ""

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            # Resolve channel name for display
            ch_info_resp = await client.get(
                f"{SLACK_API_BASE}/conversations.info",
                headers=_headers(),
                params={"channel": channel},
            )
            ch_info_resp.raise_for_status()
            ch_payload = ch_info_resp.json()
            ch_name = ch_payload.get("channel", {}).get("name", channel)

            while True:
                params: dict[str, Any] = {
                    "channel": channel,
                    "ts": thread_ts,
                    "limit": 200,
                }
                if cursor:
                    params["cursor"] = cursor

                resp = await client.get(
                    f"{SLACK_API_BASE}/conversations.replies",
                    headers=_headers(),
                    params=params,
                )
                resp.raise_for_status()
                payload = resp.json()

                err = _check_ok(payload)
                if err:
                    return err

                for msg in payload.get("messages", []):
                    messages.append(_format_message(msg))

                next_cursor = payload.get("response_metadata", {}).get("next_cursor", "")
                if not next_cursor:
                    break
                cursor = next_cursor

    except httpx.HTTPStatusError as exc:
        logger.error("get_slack_thread HTTP error: %s", exc)
        return f"Error: Slack API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("get_slack_thread request error: %s", exc)
        return f"Error: Could not reach Slack API — {exc}."

    if not messages:
        return f"No messages found for thread {thread_ts} in channel {channel}."

    header = f"Thread in #{ch_name} ({len(messages)} message(s)):\n\n"
    return header + "\n".join(messages)


@mcp.tool()
async def list_unread_slack(channel: str = "") -> str:
    """
    List recent Slack messages from the last 24 hours across channels the bot has joined.

    If a channel ID or name is provided, restricts results to that channel.
    Returns messages sorted by recency, showing channel, time, sender, and text.

    Args:
        channel: Optional channel ID (C01234ABCDE) or name to restrict results.
                 Leave empty to scan all joined channels (up to 10 most active).
    """
    if not _configured():
        return "Error: SLACK_BOT_TOKEN is not configured."

    oldest_ts = str(
        (datetime.now(tz=timezone.utc) - timedelta(hours=24)).timestamp()
    )

    all_messages: list[tuple[float, str]] = []  # (ts_float, formatted_line)

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            if channel:
                # Single channel mode
                channels_to_scan = [{"id": channel, "name": channel}]
            else:
                channels = await _get_channels(client)
                if not channels:
                    return "Error: Could not retrieve Slack channels — check bot permissions."
                channels_to_scan = channels[:_SEARCH_CHANNEL_LIMIT]

            for ch in channels_to_scan:
                ch_id = ch.get("id", "")
                ch_name = ch.get("name", ch_id)

                messages = await _get_channel_history(
                    client, ch_id, oldest=oldest_ts, limit=50
                )

                for msg in messages:
                    ts_str = msg.get("ts", "0")
                    try:
                        ts_float = float(ts_str)
                    except ValueError:
                        ts_float = 0.0
                    all_messages.append((ts_float, _format_message(msg, ch_name)))

    except httpx.HTTPStatusError as exc:
        logger.error("list_unread_slack HTTP error: %s", exc)
        return f"Error: Slack API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("list_unread_slack request error: %s", exc)
        return f"Error: Could not reach Slack API — {exc}."

    if not all_messages:
        scope = f"channel {channel}" if channel else "any joined channels"
        return f"No Slack messages found in the last 24 hours in {scope}."

    # Sort newest first
    all_messages.sort(key=lambda x: x[0], reverse=True)
    lines = [line for _, line in all_messages]

    header = f"Recent Slack messages (last 24 h) — {len(lines)} message(s):\n\n"
    return header + "\n".join(lines)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
