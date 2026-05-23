"""
Gmail MCP server — exposes search_gmail, get_gmail_thread, list_unread_gmail as MCP tools.
Run standalone: python -m backend.mcp_servers.gmail_server
"""

import base64
import logging
import os
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

GMAIL_CLIENT_ID = os.getenv("GMAIL_CLIENT_ID", "")
GMAIL_CLIENT_SECRET = os.getenv("GMAIL_CLIENT_SECRET", "")
GMAIL_REFRESH_TOKEN = os.getenv("GMAIL_REFRESH_TOKEN", "")
GMAIL_ACCESS_TOKEN = os.getenv("GMAIL_ACCESS_TOKEN", "")  # injected by workers when OAuth connected

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

mcp = FastMCP("gmail")


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _configured() -> bool:
    # OAuth path: injected access token takes precedence
    if GMAIL_ACCESS_TOKEN:
        return True
    # Legacy path: refresh token credentials
    return bool(GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN)


async def _get_access_token(client: httpx.AsyncClient) -> str:
    """Return a valid Gmail access token — either injected directly or via refresh token exchange."""
    # OAuth path: use the pre-refreshed token injected by the worker
    if GMAIL_ACCESS_TOKEN:
        return GMAIL_ACCESS_TOKEN

    # Legacy path: exchange refresh token for a short-lived access token
    resp = await client.post(
        OAUTH_TOKEN_URL,
        data={
            "client_id": GMAIL_CLIENT_ID,
            "client_secret": GMAIL_CLIENT_SECRET,
            "refresh_token": GMAIL_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
    )
    if resp.status_code == 400:
        detail = resp.json().get("error_description", resp.text)
        raise ValueError(f"OAuth2 token refresh failed: {detail}")
    if resp.status_code == 401:
        raise ValueError("OAuth2 credentials invalid — check GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN.")
    resp.raise_for_status()
    return resp.json()["access_token"]


def _auth_header(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


def _decode_body(data: str) -> str:
    """Decode a base64url-encoded Gmail message body part."""
    # Gmail uses URL-safe base64 without padding — add it back
    padded = data + "=" * (4 - len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    except Exception:
        return "[Could not decode message body]"


def _extract_text(payload: dict) -> str:
    """
    Recursively extract the best plain-text representation from a Gmail message payload.
    Prefers text/plain; falls back through multipart parts; last resort strips HTML tags.
    """
    mime = payload.get("mimeType", "")

    if mime == "text/plain":
        data = payload.get("body", {}).get("data", "")
        return _decode_body(data) if data else ""

    if mime == "text/html":
        data = payload.get("body", {}).get("data", "")
        if not data:
            return ""
        html = _decode_body(data)
        # Minimal HTML strip
        import re
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    if mime.startswith("multipart/"):
        parts = payload.get("parts", [])
        # First pass: prefer text/plain
        for part in parts:
            if part.get("mimeType") == "text/plain":
                text = _extract_text(part)
                if text:
                    return text
        # Second pass: any part
        for part in parts:
            text = _extract_text(part)
            if text:
                return text

    return ""


def _get_header(headers: list[dict], name: str) -> str:
    """Extract a header value by name (case-insensitive)."""
    name_lower = name.lower()
    for h in headers:
        if h.get("name", "").lower() == name_lower:
            return h.get("value", "")
    return ""


async def _fetch_message_metadata(
    client: httpx.AsyncClient,
    token: str,
    message_id: str,
) -> dict[str, str]:
    """Fetch Subject, From, Date for a single message."""
    resp = await client.get(
        f"{GMAIL_API_BASE}/messages/{message_id}",
        headers=_auth_header(token),
        params={
            "format": "metadata",
            "metadataHeaders": ["Subject", "From", "Date", "To"],
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    headers = payload.get("payload", {}).get("headers", [])
    return {
        "id": message_id,
        "thread_id": payload.get("threadId", ""),
        "subject": _get_header(headers, "Subject") or "(no subject)",
        "from": _get_header(headers, "From"),
        "to": _get_header(headers, "To"),
        "date": _get_header(headers, "Date"),
        "snippet": payload.get("snippet", ""),
    }


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def search_gmail(query: str) -> str:
    """
    Search Gmail messages using Gmail query syntax and return matching results.

    Supports the full Gmail search syntax, e.g.:
      "from:alice@example.com subject:budget"
      "is:unread newer_than:2d"
      "has:attachment filename:pdf"

    Returns up to 20 results with sender, subject, date, thread ID, and a snippet.

    Args:
        query: A Gmail search query string.
    """
    if not _configured():
        return "Error: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, or GMAIL_REFRESH_TOKEN not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                token = await _get_access_token(client)
            except ValueError as exc:
                return f"Error: {exc}"

            resp = await client.get(
                f"{GMAIL_API_BASE}/messages",
                headers=_auth_header(token),
                params={"q": query, "maxResults": 20},
            )

            if resp.status_code == 401:
                return "Error: Gmail access denied — OAuth2 token may have been revoked."
            if resp.status_code == 403:
                return "Error: Gmail API access forbidden — check OAuth2 scopes."
            if resp.status_code == 429:
                return "Error: Gmail rate limit exceeded — please retry shortly."
            resp.raise_for_status()

            payload = resp.json()
            message_refs = payload.get("messages", [])

            if not message_refs:
                return f"No Gmail messages found for query '{query}'."

            results: list[str] = []
            for ref in message_refs:
                try:
                    meta = await _fetch_message_metadata(client, token, ref["id"])
                    results.append(
                        f"Subject:   {meta['subject']}\n"
                        f"  From:      {meta['from']}\n"
                        f"  Date:      {meta['date']}\n"
                        f"  Thread ID: {meta['thread_id']}\n"
                        f"  Snippet:   {meta['snippet'][:200]}"
                    )
                    logger.debug("search_gmail found id=%s subject=%r", ref["id"], meta["subject"])
                except httpx.HTTPStatusError as exc:
                    logger.warning("Could not fetch message %s: %s", ref["id"], exc)

    except httpx.HTTPStatusError as exc:
        logger.error("search_gmail HTTP error: %s", exc)
        return f"Error: Gmail API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("search_gmail request error: %s", exc)
        return f"Error: Could not reach Gmail API — {exc}."

    if not results:
        return f"No Gmail messages found for query '{query}'."

    return (
        f"Found {len(results)} message(s) for '{query}':\n\n"
        + "\n\n".join(results)
    )


@mcp.tool()
async def get_gmail_thread(thread_id: str) -> str:
    """
    Fetch a complete Gmail thread and return all messages as plain text.

    Retrieves every message in the thread in chronological order, showing the
    sender, recipients, date, subject, and decoded body for each message.

    Args:
        thread_id: The Gmail thread ID (returned by search_gmail or list_unread_gmail).
    """
    if not _configured():
        return "Error: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, or GMAIL_REFRESH_TOKEN not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                token = await _get_access_token(client)
            except ValueError as exc:
                return f"Error: {exc}"

            resp = await client.get(
                f"{GMAIL_API_BASE}/threads/{thread_id}",
                headers=_auth_header(token),
                params={"format": "full"},
            )

            if resp.status_code == 401:
                return "Error: Gmail access denied — OAuth2 token may have been revoked."
            if resp.status_code == 403:
                return "Error: Gmail API access forbidden — check OAuth2 scopes."
            if resp.status_code == 404:
                return f"Error: Gmail thread '{thread_id}' not found."
            if resp.status_code == 429:
                return "Error: Gmail rate limit exceeded — please retry shortly."
            resp.raise_for_status()

            thread = resp.json()

    except httpx.HTTPStatusError as exc:
        logger.error("get_gmail_thread HTTP error: %s", exc)
        return f"Error: Gmail API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("get_gmail_thread request error: %s", exc)
        return f"Error: Could not reach Gmail API — {exc}."

    messages = thread.get("messages", [])
    if not messages:
        return f"Thread '{thread_id}' exists but contains no messages."

    parts: list[str] = []

    for i, msg in enumerate(messages, start=1):
        headers = msg.get("payload", {}).get("headers", [])
        subject = _get_header(headers, "Subject") or "(no subject)"
        from_ = _get_header(headers, "From")
        to_ = _get_header(headers, "To")
        date_ = _get_header(headers, "Date")
        body = _extract_text(msg.get("payload", {}))

        if not body:
            body = msg.get("snippet", "(no body)")

        parts.append(
            f"--- Message {i} of {len(messages)} ---\n"
            f"Subject: {subject}\n"
            f"From:    {from_}\n"
            f"To:      {to_}\n"
            f"Date:    {date_}\n\n"
            f"{body.strip()}"
        )

    logger.debug("get_gmail_thread id=%s messages=%d", thread_id, len(messages))
    return f"Gmail thread {thread_id} ({len(messages)} message(s)):\n\n" + "\n\n".join(parts)


@mcp.tool()
async def list_unread_gmail() -> str:
    """
    List unread Gmail messages, showing sender, subject, date, and a short snippet.

    Returns up to 20 unread messages ordered by recency (newest first).
    Use get_gmail_thread(thread_id) to read the full content of any result.
    """
    if not _configured():
        return "Error: GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, or GMAIL_REFRESH_TOKEN not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                token = await _get_access_token(client)
            except ValueError as exc:
                return f"Error: {exc}"

            resp = await client.get(
                f"{GMAIL_API_BASE}/messages",
                headers=_auth_header(token),
                params={"q": "is:unread", "maxResults": 20},
            )

            if resp.status_code == 401:
                return "Error: Gmail access denied — OAuth2 token may have been revoked."
            if resp.status_code == 403:
                return "Error: Gmail API access forbidden — check OAuth2 scopes."
            if resp.status_code == 429:
                return "Error: Gmail rate limit exceeded — please retry shortly."
            resp.raise_for_status()

            payload = resp.json()
            message_refs = payload.get("messages", [])

            if not message_refs:
                return "No unread Gmail messages."

            results: list[str] = []
            for ref in message_refs:
                try:
                    meta = await _fetch_message_metadata(client, token, ref["id"])
                    results.append(
                        f"Subject:   {meta['subject']}\n"
                        f"  From:      {meta['from']}\n"
                        f"  Date:      {meta['date']}\n"
                        f"  Thread ID: {meta['thread_id']}\n"
                        f"  Snippet:   {meta['snippet'][:200]}"
                    )
                    logger.debug("list_unread_gmail id=%s subject=%r", ref["id"], meta["subject"])
                except httpx.HTTPStatusError as exc:
                    logger.warning("Could not fetch message %s: %s", ref["id"], exc)

    except httpx.HTTPStatusError as exc:
        logger.error("list_unread_gmail HTTP error: %s", exc)
        return f"Error: Gmail API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("list_unread_gmail request error: %s", exc)
        return f"Error: Could not reach Gmail API — {exc}."

    if not results:
        return "No unread Gmail messages."

    return (
        f"Found {len(results)} unread message(s):\n\n"
        + "\n\n".join(results)
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
